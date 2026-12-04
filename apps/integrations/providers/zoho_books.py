import json
import re
from decimal import Decimal, InvalidOperation
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from django.conf import settings
from django.db import transaction

from apps.leads.models import Lead

from ..accounting import export_for_task, valid_id, zoho_tax_key
from ..adapters import NeedsAttention, NotConfigured
from ..models import OutboundTask

API_DOMAIN = "https://www.zohoapis.in"
API = f"{API_DOMAIN}/books/v3"
TOKEN_URL = "https://accounts.zoho.in/oauth/v2/token"
MAX_RESPONSE = 1024 * 1024
STATE_CODES = {
    "01": "JK",
    "02": "HP",
    "03": "PB",
    "04": "CH",
    "05": "UK",
    "06": "HR",
    "07": "DL",
    "08": "RJ",
    "09": "UP",
    "10": "BR",
    "11": "SK",
    "12": "AR",
    "13": "NL",
    "14": "MN",
    "15": "MZ",
    "16": "TR",
    "17": "ML",
    "18": "AS",
    "19": "WB",
    "20": "JH",
    "21": "OD",
    "22": "CG",
    "23": "MP",
    "24": "GJ",
    "26": "DN",
    "27": "MH",
    "29": "KA",
    "30": "GA",
    "31": "LD",
    "32": "KL",
    "33": "TN",
    "34": "PY",
    "35": "AN",
    "36": "TS",
    "37": "AD",
    "38": "LA",
}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def organization():
    target = settings.ZOHO_BOOKS_ORGANIZATION_ID
    if not settings.ZOHO_BOOKS_ENABLED or not (
        settings.ZOHO_BOOKS_CLIENT_ID
        and settings.ZOHO_BOOKS_CLIENT_SECRET
        and settings.ZOHO_BOOKS_REFRESH_TOKEN
        and valid_id(target)
    ):
        raise NotConfigured("Enable Zoho Books India and configure its OAuth environment.")
    return target


def validate_place(invoice):
    if (invoice.gst_rate or invoice.place_of_supply) and invoice.place_of_supply not in STATE_CODES:
        raise NeedsAttention("The invoice has no supported Zoho Books India place of supply.")


def _request_json(url, *, data=None, token=None):
    if url != TOKEN_URL and not url.startswith(f"{API}/"):
        raise NeedsAttention("Zoho Books requests are restricted to the India endpoints.")
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Zoho-oauthtoken {token}"
    body = None
    if data is not None:
        if url == TOKEN_URL:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            body = urlencode(data).encode()
        else:
            headers["Content-Type"] = "application/json"
            body = json.dumps(data, allow_nan=False).encode()
    request = Request(url, data=body, headers=headers)  # noqa: S310 - fixed HTTPS hosts checked above
    try:
        with build_opener(NoRedirect()).open(request, timeout=10) as response:  # noqa: S310 - fixed HTTPS hosts
            raw = response.read(MAX_RESPONSE + 1)
            if len(raw) > MAX_RESPONSE:
                raise NeedsAttention("Zoho Books returned an oversized response.")
        result = json.loads(raw, parse_float=Decimal)
    except HTTPError as exc:
        exc.close()
        if exc.code in (408, 429) or exc.code >= 500:
            raise OSError("Zoho Books is temporarily unavailable.") from None
        raise NeedsAttention("Zoho Books rejected the request. Review configuration in Zoho Books.") from None
    except (ValueError, UnicodeError):
        raise NeedsAttention("Zoho Books returned an unreadable response.") from None
    if not isinstance(result, dict):
        raise NeedsAttention("Zoho Books returned an unexpected response.")
    return result


def _token():
    data = _request_json(
        TOKEN_URL,
        data={
            "grant_type": "refresh_token",
            "client_id": settings.ZOHO_BOOKS_CLIENT_ID,
            "client_secret": settings.ZOHO_BOOKS_CLIENT_SECRET,
            "refresh_token": settings.ZOHO_BOOKS_REFRESH_TOKEN,
        },
    )
    token = data.get("access_token")
    if (
        not isinstance(token, str)
        or not re.fullmatch(r"[A-Za-z0-9._-]{1,2048}", token)
        or data.get("api_domain") != API_DOMAIN
    ):
        raise NotConfigured("Zoho Books OAuth did not return a usable India access token.")
    return token


def _books(path, org, token, *, params=None, data=None):
    query = urlencode({"organization_id": org, **(params or {})})
    result = _request_json(f"{API}/{path}?{query}", data=data, token=token)
    if result.get("code") != 0:
        raise NeedsAttention("Zoho Books did not accept the request. Review the mapped records.")
    return result


def _request_invoice(export):
    invoice = export.invoice
    rate = float(invoice.taxable_amount)
    if Decimal(str(rate)) != invoice.taxable_amount:
        raise NeedsAttention("The invoice price cannot be represented exactly for Zoho Books.")
    line = {"item_id": export.mapping["service_item"], "rate": rate, "quantity": 1}
    tax_key = zoho_tax_key(invoice)
    line["tax_id"] = export.mapping[tax_key] if tax_key else ""
    body = {
        "customer_id": export.party,
        "invoice_number": invoice.number,
        "reference_number": invoice.number,
        "date": invoice.issued_on.isoformat(),
        "due_date": invoice.due_on.isoformat(),
        "is_inclusive_tax": False,
        "line_items": [line],
    }
    if invoice.place_of_supply:
        body["place_of_supply"] = STATE_CODES[invoice.place_of_supply]
    return body


def _money_matches(value, expected):
    try:
        return Decimal(str(value)) == expected
    except InvalidOperation:
        return False


def _match_remote(export, remote, expected):
    invoice = export.invoice
    if not isinstance(remote, dict):
        raise NeedsAttention("Zoho Books did not return a verifiable invoice.")
    identifier = str(remote.get("invoice_id", ""))
    lines = remote.get("line_items")
    line = lines[0] if isinstance(lines, list) and len(lines) == 1 and isinstance(lines[0], dict) else {}
    tax_total = invoice.cgst + invoice.sgst + invoice.igst
    if (
        not valid_id(identifier)
        or remote.get("status") != "draft"
        or remote.get("invoice_number") != invoice.number
        or remote.get("reference_number") != invoice.number
        or str(remote.get("customer_id")) != export.party
        or remote.get("currency_code") != "INR"
        or remote.get("date") != expected["date"]
        or remote.get("due_date") != expected["due_date"]
        or (invoice.customer_gstin and remote.get("gst_no") != invoice.customer_gstin)
        or (invoice.place_of_supply and remote.get("place_of_supply") != expected["place_of_supply"])
        or str(line.get("item_id")) != export.mapping["service_item"]
        or str(line.get("tax_id") or "") != expected["line_items"][0]["tax_id"]
        or not _money_matches(line.get("quantity"), Decimal("1"))
        or not _money_matches(line.get("rate"), invoice.taxable_amount)
        or not _money_matches(remote.get("sub_total"), invoice.taxable_amount)
        or not _money_matches(remote.get("tax_total"), tax_total)
        or not _money_matches(remote.get("total"), invoice.total)
    ):
        raise NeedsAttention("The Zoho Books draft conflicts with the issued invoice. Review it outside the CRM.")
    return identifier


@transaction.atomic
def _reserve_attempt(task, export):
    # Line up the final eligibility check with the enquiry lock used by cancellation.
    Lead.objects.select_for_update().get(pk=export.invoice.lead_id)
    current = OutboundTask.objects.select_for_update().get(pk=task.pk)
    if current.status != OutboundTask.Status.SYNCING or current.result.get("write_attempted"):
        raise NeedsAttention("A Zoho Books write may already have occurred. Verify the draft before retrying.")
    export_for_task(current)
    current.result = {**current.result, "write_attempted": True}
    current.save(update_fields=["result", "updated_at"])


def _verify_item(export, org, token):
    item_id, account = export.mapping["service_item"], export.mapping["sales_account"]
    item = _books(f"items/{item_id}", org, token).get("item")
    if not isinstance(item, dict) or str(item.get("item_id")) != item_id or item.get("status") != "active":
        raise NeedsAttention("The mapped Zoho Books item is missing or inactive.")
    if item.get("account_id"):
        if str(item["account_id"]) == account:
            return
    elif isinstance(item.get("name"), str) and 0 < len(item["name"]) <= 100:
        # The published Get Item schema can omit the account ID. Check the documented account filter.
        listing = _books("items", org, token, params={"name": item["name"], "account_id": account})
        items, page = listing.get("items"), listing.get("page_context")
        if (
            isinstance(items, list)
            and isinstance(page, dict)
            and page.get("has_more_page") is False
            and any(
                isinstance(row, dict)
                and str(row.get("item_id")) == item_id
                and str(row.get("account_id") or account) == account
                for row in items
            )
        ):
            return
    raise NeedsAttention("The Zoho Books item's sales account does not match the owner mapping.")


def send(task):
    export = export_for_task(task)
    org = organization()
    if org != export.target:
        raise NeedsAttention("The configured Zoho Books organization changed after the export was queued.")
    token = _token()
    validate_place(export.invoice)
    payload = _request_invoice(export)
    _verify_item(export, org, token)
    if export.invoice.customer_gstin:
        contact = _books(f"contacts/{export.party}", org, token).get("contact", {})
        if not isinstance(contact, dict) or contact.get("gst_no") != export.invoice.customer_gstin:
            raise NeedsAttention("The mapped Zoho Books contact does not match the recipient GST registration.")
    result = _books("invoices", org, token, params={"invoice_number": export.invoice.number})
    matches = result.get("invoices")
    page = result.get("page_context")
    if not isinstance(matches, list) or not isinstance(page, dict) or page.get("has_more_page") is not False:
        raise NeedsAttention("Zoho Books returned an incomplete invoice lookup.")
    if matches:
        if len(matches) != 1 or not isinstance(matches[0], dict):
            raise NeedsAttention("Multiple Zoho Books records match this invoice number.")
        remote_id = str(matches[0].get("invoice_id", ""))
        if not valid_id(remote_id) or matches[0].get("invoice_number") != export.invoice.number:
            raise NeedsAttention("The Zoho Books lookup did not return the exact invoice number.")
        remote = _books(f"invoices/{remote_id}", org, token).get("invoice")
        identifier = _match_remote(export, remote, payload)
        if identifier != remote_id:
            raise NeedsAttention("The Zoho Books invoice identifier does not match the lookup.")
        return identifier, {**task.result, "reconciled": True}
    _reserve_attempt(task, export)
    try:
        remote = _books(
            "invoices",
            org,
            token,
            params={
                "send": "false",
                "ignore_auto_number_generation": "true",
            },
            data=payload,
        ).get("invoice")
    except Exception:  # noqa: BLE001 - every uncertain remote write is held for reconciliation
        raise NeedsAttention("Zoho Books may have created a draft. Retry will only look up this invoice.") from None
    return _match_remote(export, remote, payload), {"write_attempted": True, "reconciled": True}

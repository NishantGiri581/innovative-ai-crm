"""Google Calendar sync (Calendar API v3, via plain REST — no new dependency). Follow-ups and
travel departures are mirrored to one calendar so staff see them alongside everything else they
already use Google Calendar for.

Auth: a standard OAuth2 "refresh token" grant (no browser flow in this project — the refresh token
is obtained once, outside the CRM, via Google's own OAuth consent screen for the
``https://www.googleapis.com/auth/calendar`` scope; see docs/installation.md). The short-lived
access token this exchanges for is never stored — it's fetched fresh for each ``process_outbox``
run (at most once every 5 minutes, well under Google's rate limits).

Create vs. update vs. delete: ``task.payload["existing_event_id"]`` (filled in by
``services.enqueue_calendar_sync`` from the last successful sync of the same CRM object) tells
``send`` whether to POST a new event or PATCH/DELETE the one already on the calendar, so an edited
or cancelled follow-up updates the same event instead of leaving a stale duplicate.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

from django.conf import settings

from ..adapters import NotConfigured
from ..models import OutboundTask

TOKEN_URL = "https://oauth2.googleapis.com/token"
CALENDAR_BASE = "https://www.googleapis.com/calendar/v3"
REQUEST_TIMEOUT = 15


def _require_config():
    if not (settings.GOOGLE_CLIENT_ID and settings.GOOGLE_CLIENT_SECRET and settings.GOOGLE_REFRESH_TOKEN):
        raise NotConfigured(
            "Google Calendar is not configured: set GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET and "
            "GOOGLE_REFRESH_TOKEN — see docs/installation.md."
        )


def _get_access_token() -> str:
    body = urllib.parse.urlencode(
        {
            "client_id": settings.GOOGLE_CLIENT_ID,
            "client_secret": settings.GOOGLE_CLIENT_SECRET,
            "refresh_token": settings.GOOGLE_REFRESH_TOKEN,
            "grant_type": "refresh_token",
        }
    ).encode()
    request = urllib.request.Request(  # noqa: S310 - fixed https://oauth2.googleapis.com host
        TOKEN_URL, data=body, method="POST", headers={"Content-Type": "application/x-www-form-urlencoded"}
    )
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:  # noqa: S310
            return json.loads(response.read())["access_token"]
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        raise RuntimeError(f"Google token refresh failed ({exc.code}): {detail[:500]}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Google OAuth unreachable: {exc.reason}") from exc


def _request(method: str, path: str, token: str, body: dict | None = None) -> dict:
    url = f"{CALENDAR_BASE}/{path}"
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(  # noqa: S310 - fixed https://www.googleapis.com host
        url, data=data, method=method, headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:  # noqa: S310
            raw = response.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        if exc.code == 410 and method == "DELETE":
            return {}  # already gone — nothing left to do
        detail = exc.read().decode("utf-8", "replace")
        raise RuntimeError(f"Google Calendar API {exc.code}: {detail[:500]}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Google Calendar API unreachable: {exc.reason}") from exc


def send(task: OutboundTask) -> str:
    """``task.payload``: ``{summary, description, start, end}`` (ISO datetimes, naive — interpreted
    in ``settings.TIME_ZONE``), plus ``existing_event_id`` (update/delete) and ``delete`` (bool)."""
    _require_config()
    token = _get_access_token()
    calendar_id = urllib.parse.quote(settings.GOOGLE_CALENDAR_ID, safe="")
    existing_event_id = task.payload.get("existing_event_id")

    if task.payload.get("delete"):
        if not existing_event_id:
            return ""  # nothing was ever created; nothing to delete
        _request("DELETE", f"calendars/{calendar_id}/events/{existing_event_id}", token)
        return existing_event_id

    event = {
        "summary": task.payload.get("summary", ""),
        "description": task.payload.get("description", ""),
        "start": {"dateTime": task.payload["start"], "timeZone": settings.TIME_ZONE},
        "end": {"dateTime": task.payload["end"], "timeZone": settings.TIME_ZONE},
    }
    if existing_event_id:
        result = _request("PATCH", f"calendars/{calendar_id}/events/{existing_event_id}", token, event)
        return result.get("id", existing_event_id)
    result = _request("POST", f"calendars/{calendar_id}/events", token, event)
    return result["id"]

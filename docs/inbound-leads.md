# Phase 27 inbound leads

Choose an active branch under **Integrations → Settings**. Automated enquiries use that branch for
customer matching and employee assignment. The CRM keeps an eligible existing customer's assignee.
Otherwise it rotates among active sales staff, with a branch manager and then an owner as fallbacks.
Conflicting matches in the branch are held for the owner's review. Email-only enquiries keep the
phone field empty and use an email follow-up.

| Source | Intake and activation |
|---|---|
| Website form | Enable the existing website form in Integrations. Use or embed `/public/enquiry/`. Its GET response issues a signed two-hour submission token. A custom website backend can use the signed relay instead. |
| WhatsApp | Use `/public/whatsapp/webhook/` with `WHATSAPP_APP_SECRET`, `WHATSAPP_VERIFY_TOKEN` and `WHATSAPP_PHONE_NUMBER_ID`. Messages are matched by international phone number. A new number creates a customer, enquiry and follow-up. Later messages attach to an eligible open enquiry in the branch. Delivery statuses do not open enquiries. |
| Meta Lead Ads | Enable Lead Ads in Integrations and set `META_APP_SECRET`, `META_VERIFY_TOKEN` and `META_PAGE_ACCESS_TOKEN`. Use `/public/facebook/webhook/`. The existing worker reads the accepted lead ID from Meta Graph using the Page token. |
| Website backend, email, Telegram, Google, telephony | Send normalized events through the signed relay below. Use the corresponding `INBOUND_*_SECRET` from `.env.example`. The website relay also requires the owner to enable website intake. |

## Signed relay

POST JSON to `/public/inbound/<provider>/` where `provider` is `website`, `email`, `telegram`, `google`
or `telephony`. A relay you control verifies the original provider's delivery before it normalizes
and signs the event. Use a separate secret per source. Keep these secrets in the protected service
environment and relay configuration. For a website form the relay belongs on the server.

| Relay source | Suggested input mapping |
|---|---|
| Website | Use a stable form submission ID and carry through campaign parameters. |
| Email | Use the mail service delivery ID and a verified sender address. Forward enquiry text only. |
| Telegram | Use a namespaced bot update ID. Forward a voluntarily supplied contact from a private enquiry. |
| Google | Use the Google lead submission ID. Map the lead-form name, contact, campaign and form fields. |
| Telephony | Use the provider call or qualified-enquiry ID and the caller's number. Forward only the chosen event for each call. |

Send `X-Inbound-Timestamp` as Unix seconds and `X-Inbound-Signature` as
`sha256=<lowercase hex HMAC-SHA256>`. The signed bytes are
`<provider>.<timestamp>.<raw request body>`, using the corresponding environment secret as the
HMAC key. The timestamp may differ from the server clock by at most five minutes. Sign the exact
body sent and reuse the original `event_id` when retrying a delivery. Requests are limited to 128 KiB.

```json
{
  "event_id": "example-google-submission-1",
  "name": "Example Traveller",
  "email": "traveller@example.test",
  "destination": "Goa",
  "utm_source": "google",
  "utm_campaign": "summer",
  "campaign_id": "example-campaign"
}
```

`event_id` is required and allows 1–180 ASCII letters, digits or `_.:=+/-`. Supply a name and
at least one of `phone` or `email`. A phone number can use international `+` notation or the CRM's
default national format. Optional fields are `destination`, `travel_start`, `travel_end`,
`travellers`, `budget`, `message`, all five standard UTM fields, `referral`, `campaign_id`,
`ad_id`, `form_id` and `page_id`. Use ISO dates and decimal strings for amounts. The CRM accepts
enquiry details and attribution only. Keep attachments, recordings and raw mail out of the relay.

A 200 acknowledges the durable event, including a duplicate or an event held for review. A 400
means the relay payload failed validation, a 403 means the signature or activation check failed,
a 413 means the payload exceeded the intake size limit, and a 415 means the relay requires a JSON
content type. The first accepted event for a provider and ID wins. Use a new upstream ID only for a
distinct enquiry.

## Recovery and verification

CRM mutations, their audit rows, the first follow-up and inbox completion commit together. The
existing `process_outbox` worker picks up pending inbound events, including Meta Lead Ads and events
interrupted after receipt. Owners can retry failed events from **Integrations**. A Meta retry queues
another worker attempt. An accepted event retains its configured branch across retries. The enquiry
shows attribution under its normal access rules. Successfully linked inbox rows retain attribution
and record links while clearing the temporary contact payload. Failed rows keep the data needed for
retry and show a sanitized error.

The Django integration tests use synthetic requests, generated signatures, and mocked Graph
responses. They cover local acceptance, validation, permissions, replay and recovery. Provider
accounts, upstream relay configuration and public webhook delivery require separate verification.
See [Meta's lead retrieval documentation](https://developers.facebook.com/docs/marketing-api/guides/lead-ads/retrieving/).

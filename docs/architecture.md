# Architecture — Innovative Ai CRM

Status: Phase 25 adds local trip finance, alongside the Phase 26 accounting exports.

## Deployment model

- **One installation = one customer business = one PostgreSQL database.** The `Business`
  table holds exactly one row (DB check constraint `business_singleton`).
- A business has many **branches**. Staff are assigned to branches.
- Server: Ubuntu LTS (v1 official target). Staff use any modern browser over the office LAN.
  Gunicorn (app) behind Caddy (HTTPS, static files), managed by systemd. *(Ops files arrive in phase 7.)*
- **Offline-capable core:** no CDN, web fonts, telemetry or hosted authentication. Optional
  external integrations are not required for local CRM use and run only when configured.

## Stack (pinned in `uv.lock`)

| Component | Version | License |
|---|---|---|
| Python | 3.12–3.14 (dev: 3.13) | PSF |
| Django | 5.2.19 (LTS) | BSD-3-Clause |
| psycopg (binary) | 3.3.9 | LGPL-3.0 (dynamic linking; notice required in release) |
| asgiref | 3.13.0 | BSD-3-Clause |
| sqlparse | 0.6.1 | BSD-3-Clause |
| PostgreSQL | 16 on Ubuntu 24.04 (dev: 15) | PostgreSQL License |

Dev-only: pytest, pytest-django, ruff (MIT/BSD). Every release bundle carries `THIRD_PARTY_NOTICES.md` with full licence texts (licence gate in `ops/scripts/third_party_notices.py`).

## Code layout

```
config/            settings (base/dev/test/prod), urls, wsgi, tiny .env loader (config/env.py)
apps/organizations Business (singleton) and Branch
apps/accounts      User (role + branches), login throttle, permissions, staff management
apps/audit         AuditEvent model + record_event() service + owner audit page
apps/customers     Customer, phone normalization, scoped selectors, services (create/update/merge)
apps/leads         Pipeline + Stage (industry presets), Lead (enquiry), Activity timeline, owner pipeline settings
apps/followups     FollowUp (one pending per enquiry), overdue/today/upcoming buckets, contact logging
apps/travel        TravelEnquiry (1:1 with a travel lead), quotes, TravelBooking (1:1 with a deal), booking lifecycle
apps/reports       Owner/manager dashboard (filters, conversion, sales, travel views), CSV exports
apps/imports       CSV enquiry import: ImportBatch preview → confirm once
apps/assistant     Rule-based offline assistant (read-only, permission-scoped questions)
apps/sales         Deal (1:1 with a won lead), Payment entries, close won/lost, reopen, Indian money format
apps/integrations  Durable outbox/inbox for external services, website enquiry form (see "Integrations" below)
templates/         base layout, partials, per-feature pages
static/            local CSS and favicon only
tests/             cross-cutting tests (permission matrix, branch isolation, offline)
```

## Roles and permission matrix

All rules live in `apps/accounts/permissions.py`. Views never filter by role by hand.

| Capability | Owner | Manager | Sales Staff |
|---|---|---|---|
| Business settings | edit | – (403) | – (403) |
| Branch list | all branches | assigned branches | assigned branches |
| Create / edit branches | yes | – (403) | – (403) |
| Staff list | everyone | staff in own branches (read-only) | redirected to own profile |
| Staff profile | anyone | own-branch staff; others 404 | self only; others 404 |
| Create / edit staff, change roles | yes | – (403) | – (403) |
| Reset a staff password | yes (not self) | – (403) | – (403) |
| CRM records (customers, leads, follow-ups — later phases) | all | records in assigned branches | records assigned to them |
| Customers: list, search, profile, edit | all | customers in assigned branches | customers assigned to them |
| Customers: choose branch / assignee | any branch, staff of that branch | own branches, own-branch staff | own branches, always self |
| Duplicate review and merge | all | within own branches (strict: not customers seen only via an enquiry) | – (403) |
| Customers seen via an enquiry | – | customers of enquiries in own branches | customers of enquiries assigned to them |
| Enquiries: list, board, detail, edit, stage move, notes | all | enquiries in assigned branches | enquiries assigned to them |
| Enquiries: reassign branch/staff | yes | within own branches/staff | – (404) |
| Travel: trip details, record quote | all | own branches | own enquiries |
| Pipelines: enable presets, edit stages, default | yes | – (403) | – (403) |
| Follow-ups: lists, counts, schedule, record contact, cancel | all | own branches | own enquiries |
| Close won / lost, confirm booking, mark trip completed | all | own branches | own enquiries |
| Reopen a lost enquiry | yes | own branches | – (404) |
| Record a payment | all | own branches | own enquiries |
| Void a payment entry, cancel a booking or sale, correct a sale amount | yes | own branches | – (404) |
| Business dashboard, CSV export | all | own branches | – (403) |
| CSV import (preview + confirm own uploads) | yes | own branches/staff only | – (403) |
| Offline assistant | all | own branches | own enquiries |
| Edit a closed (won/lost) enquiry | yes (won: money/trip fields locked) | own branches (same) | – |
| Audit history | all | – (403) | – (403) |

Rules:

- **403** when the role may never do this; **404** when the record exists but is outside the
  user's scope (so IDs cannot be probed).
- `scope_records(user, qs, branch_field, assignee_field)` is the shared rule for every
  branch-owned, staff-assigned record type in later phases.
- Deactivated users lose access on their next request (Django re-checks `is_active`).
- Role/branch changes take effect immediately (checked per request, nothing cached).
- At least one active Owner must always exist; an owner cannot demote or deactivate themself.
  Owner rows are locked (`select_for_update`) before this rule is validated, so two owners
  cannot demote each other concurrently.

Tested by `tests/test_permission_matrix.py` (51 role×page cases), `tests/test_branch_isolation.py` and
`apps/customers/tests/test_customers.py` (customer list/search/detail/edit per role, tampering, merge scope).

## Customers (phase 2)

- **Phone normalization** (`apps/customers/phone.py`): stored as `+<country><number>` digits only.
  Numbers without `+` are Indian national numbers (10 digits; leading `0` or `91` accepted),
  so `98765 43210`, `098765-43210`, `+91 98765 43210` and `0091 9876543210` are the same customer.
  Other countries must be entered with `+` and country code.
- **Find or add:** the Customers search box takes a phone or name. If a phone has no visible
  match, the page says whether the number exists in another branch/staff scope (count only —
  no name or details) and offers *Add new customer with this number*.
- **Duplicates:** creating or editing a customer whose phone or alternate phone matches an
  existing active customer requires an explicit confirmation (shared family numbers are common).
  Visible matches are listed by name; out-of-scope matches are shown as a count only.
- **Double-submit safety:** the create form carries a one-time `creation_token` (unique column).
  A repeated submit returns the customer created the first time.
- **Merge:** owners and managers merge duplicates within their scope. Both rows are locked
  (`select_for_update`); blanks on the kept record are filled from the duplicate; notes are
  appended; the duplicate is kept as `merged_into` history, hidden from lists, and its URL
  redirects to the kept record. Enquiries will be moved in the same transaction from phase 3.
- **Sales staff** always own the customers they create; tampered `assigned_to`/`branch`
  values are ignored or rejected.
- Search uses `pg_trgm` GIN indexes (`TrigramExtension` in the first customers migration;
  `pg_trgm` is a trusted extension, so the database owner can create it). See `docs/performance.md`.

## Enquiries and pipelines (phase 3)

- **Pipelines and stages** are data, not code. `apps/leads/presets.py` defines the
  **Tour & Travel** preset — ordered stages of kind `open`, `won` or `lost`. Owners can also
  create their own custom pipelines. One pipeline per preset (DB constraint), exactly one
  default (partial unique index). The owner enables presets, renames/reorders/adds open stages
  and switches stages off (blocked while open enquiries sit in them; won/lost stages cannot be
  switched off). Stage `key`s are stable identifiers, so renaming never breaks behaviour.
- Existing installations get a default pipeline matching the business type (data migration
  `leads.0002`); `setup_business` creates it on new installs.
- **Lead (enquiry)**: customer, pipeline, stage, denormalized `status`, branch, assignee, source
  (walk-in, phone, WhatsApp, website, referral, social, CSV import, other), "looking for",
  expected value (decimal, ≥ 0). Created from the customer profile (find-or-add first), with the
  same branch/assignee rules as customers (shared `apps/accounts/assignment.py`) and a one-time
  creation token. Stage moves go only to **active open stages of the lead's own pipeline**;
  Won/Lost are reached only through the close actions (phase 5).
- **Activity timeline** (`Activity`): created, note, stage change, reassignment, edit, quote.
  Every write updates `last_activity_at`/`updated_at` (used for sorting and, later, the
  "no activity this week" assistant rule).
- **Concurrency:** stage moves, notes, reassignment, quote and edits lock the lead row. Edits
  carry the `updated_at` they were rendered with and are refused if the row changed (same for
  customer edits), and only the form's fields are written.
- **Customer visibility** now also includes customers of enquiries in the user's scope (a
  customer from branch A who enquires at branch B is visible to B's manager and the assigned
  salesperson). **Changing** a customer — edit, reassign, merge, duplicate review — and the
  customer's audit history use the strict branch/assignee scope (`customers_owned_by`).
- **Stage integrity under concurrency:** switching a stage off locks the pipeline and all its
  stages; lead moves and creates take a `FOR SHARE` lock on the target stage (shared locks do not
  block each other). Open stages must have unique order numbers below the Won/Lost stages; Won/Lost
  positions are fixed. Creating an enquiry share-locks the customer and refuses merged customers.

## Follow-ups (phase 4)

- `FollowUp`: enquiry, due time, channel (call, WhatsApp, visit, meeting, email, other), purpose,
  status (pending / done / cancelled), outcome and notes when completed. **At most one pending
  follow-up per enquiry** (partial unique constraint) — scheduling again reschedules it.
- `branch` and `assigned_to` mirror the enquiry so lists and counts use indexed scoping
  (`scope_records`); **all** of an enquiry's follow-ups (pending and history) move with it on
  reassignment, so a previous owner stops seeing them. Who completed a follow-up stays in `completed_by`.
- Buckets (local time zone): **overdue** = pending, due before today; **today** = pending, due
  today; **upcoming** = next 7 days; **done** = completed today. One aggregate query gives all
  four counts (dashboard + tab badges).
- **Record a call / contact** (lead page): channel + outcome + notes, completes the pending
  follow-up and optionally schedules the next one in the same transaction. The form carries the
  pending follow-up id and the enquiry version (`updated_at`) it was rendered with. Schedule,
  reschedule, contact and cancel all refuse a stale or repeated form (every follow-up action bumps
  the version), so a double click or an old tab cannot complete, overwrite or cancel a newer follow-up.
- New enquiries can get their first follow-up on the create page (used by the travel flow).
- Due times: not in the past (5-minute grace), at most one year ahead. Closed enquiries cannot get
  new follow-ups (contacts can still be logged); closing an enquiry (phase 5) cancels its pending one.
- Dashboard (all roles) is now a work queue: overdue / due today / done today / open enquiries,
  with the first 8 overdue and today items.

## Closing enquiries, deals and payments (phase 5)

- **Close as won** (`apps/sales/services.py::close_won_in_transaction`, shared with travel):
  one transaction locks the enquiry row, re-checks it is open (and the page version), creates the
  `Deal` (amount > 0, sale date not in the future nor before the enquiry), moves the enquiry to the
  pipeline's won stage, sets `status=won`/`closed_at`, cancels the pending follow-up, writes the
  timeline entry and the `deal.won` audit event. **One deal per enquiry**: the row lock makes a
  repeat or concurrent close wait and then see the enquiry closed (it gets the existing deal), and
  `Deal.lead` is one-to-one, so the database rejects a second deal in any case. Verified with a real
  two-connection concurrency test.
- **Close as lost**: reason (price, bought elsewhere, not interested, no response, not available,
  postponed, other) + notes; cancels the pending follow-up; audit `lead.lost`. Owners/managers can
  **reopen** a lost enquiry (back to the first open stage). Won enquiries are never reopened — the
  sale/booking is cancelled instead.
- **Deal** keeps the credited branch and staff at the time of the win (for reports).
- **Payments** are manual entries (date, amount, method: cash/UPI/bank/card at counter/cheque/other,
  optional reference and note). No gateway, no card data, no automatic collection. A one-time token
  makes double submits idempotent; the deal row is locked and payments above the pending balance or on
  cancelled deals are refused. **Pending = amount − sum of non-void payments**, always computed from
  the saved entries. Wrong entries are **voided** (owner/manager, with reason) — never deleted.
- **Corrections:** owners/managers can correct a sale/package amount (audited `deal.amount_corrected`,
  never below what was already received) and cancel a non-travel sale (reason; deal and payments kept).
- **Closed enquiries:** sales staff cannot edit them; owners/managers can edit source and "looking for"
  only — on a won enquiry the expected value and trip details are locked because the deal/booking
  is the source of truth. Reports and travel views read trip dates from `TravelBooking`.
- **Reassigning a won enquiry** moves its visibility (deals follow the enquiry's scope) but not the
  sales credit: `Deal.branch`/`Deal.assigned_to` keep who closed it, for reports.
- **Customer merge** moves enquiries *and* deals to the kept customer (including a deal committed by a
  close-won that held the enquiry lock while the merge waited).
- **Lock order:** every closing, booking, payment, void and cancel path locks the enquiry row first,
  then the deal, then the booking/payment row, so concurrent actions queue instead of deadlocking
  (tested with two real connections: payment vs booking cancel, and two payments exceeding pending).
- Money: `DecimalField(12, 2)` everywhere; displayed with Indian grouping (₹12,34,567.00).

## Business dashboard and exports (phase 6)

- `/reports/` (owner, manager — managers see only their branches). Filters: date range (default
  this month, at most 366 days), branch, staff; filters only narrow the user's scope.
- Numbers: new enquiries (created in range), won / lost (closed in range), **win rate = won ÷
  (won + lost)**, open now, sales value (active deals with a sale date in range — cancelled sales
  excluded), payments received in range, pending on all active sales, follow-ups overdue/today;
  tables by branch, staff and source; open enquiries by stage per pipeline.
- **Tour & Travel views** (when the preset is on): new enquiries (7 days), quotes awaiting
  response, confirmed bookings and value, upcoming departures (30 days), pending balances on active
  bookings, travel follow-ups. Trip dates come from the booking.
- **CSV exports** of enquiries and sales, built from the same scoped querysets and filters, streamed,
  capped at 50,000 rows, `Cache-Control: no-store`, audited (`export.enquiries` / `export.sales` with
  row count and filters). Every cell starting with `= + - @ TAB CR` is prefixed with `'` so
  spreadsheets never execute it (phone numbers therefore appear as `'+91…`).

## CSV import (phase 6)

- Owners/managers upload a UTF-8 CSV (≤ 1 MB, ≤ 2,000 rows) into a chosen pipeline. Columns: name, phone
  (required), alt_phone, email, city, source, looking_for, branch (code), assigned_to (username),
  next_followup, notes, and for travel: destination, departure_city, travel_start, travel_end,
  travellers, budget. Template download on the page.
- **Preview** (nothing saved): each row is validated with the same rules as the forms (phone
  normalisation, branch/staff within the uploader's scope, travel form validation, dates/amounts) and
  shows ✕ errors (row skipped) and ⚑ flags for review: existing customer in scope (the enquiry is added
  to that record), open enquiry already in this pipeline, same phone earlier in the file, unknown source.
  A phone that belongs to a customer outside the uploader's scope is an error (no hidden duplicates).
- **Confirm** runs in one transaction with the batch row locked and re-validates against current data.
  Retry-safe: a confirmed batch returns its first result; each enquiry has a deterministic creation
  token (unique); the same file content (SHA-256) can be confirmed only once — enforced by a partial
  unique index, so even two batches of one file confirmed at the same moment import once. Discard is an
  atomic conditional update. The parsed rows are deleted after confirmation or discard, and previews left
  unreviewed for 7 days are cleared by `manage.py purge_import_previews` (run daily). Audit `import.confirmed` with counts. No public form, no background sync.

## Offline assistant (phase 6)

- `/assistant/` — labelled "Rule-based · offline": no language model, no network, GET-only, read-only.
- Questions: overdue follow-ups; enquiries with no activity this week (7 days); my next actions (my
  overdue/today follow-ups, then my open enquiries with no follow-up); open enquiries without a
  follow-up; **trips departing this week**; **active bookings with a pending balance**. Free text is
  matched by keywords; unknown questions get a clear "I can only answer…" message.
- Every answer shows the count, the rule used, and links to the records, built from the same
  permission-scoped queries as the rest of the CRM.

## Tour & Travel preset

- Stages: New Enquiry → Requirements Collected → Quote Shared → Follow-up → **Booking Confirmed**
  (won) → Trip Completed (won); **Lost** (lost).
- `TravelEnquiry` (1:1 with the lead, separate table so shared screens stay compact):
  destination, departure city, tentative start/end dates, travellers (1–999), budget (₹, ≥ 0),
  package requirements, itinerary notes, quoted amount, currency (INR default; USD, EUR, GBP,
  AED, SGD, THB), quote date, optional active catalog package.
- **Destination/package catalog** (Phase 14): owners create case-insensitively unique destination
  and package codes. Managers may view active catalog records; sales staff cannot manage it.
  Packages store manually maintained selling price/currency, nights/days, inclusions and
  exclusions. They are catalog references only: no live availability or supplier confirmation
  is implied, and enquiries may select an active package or an existing inactive package that
  was already attached.
- **Fixed departures/group tours** (Phase 15): owners create manually maintained fixed departure
  schedules and one group tour per departure. Managers may view but cannot mutate schedules.
  Date, seat, price and one-tour-per-departure invariants are enforced in forms and PostgreSQL.
  Seat availability becomes zero for closed/cancelled departures; confirmation requires an open
  departure and completion requires the departure to end first. No supplier or GDS availability
  is inferred or claimed.
- **Itinerary revisions** (Phase 16): enquiries have numbered immutable draft/shared/final itinerary
  revisions. Draft revisions are editable; sharing locks business content; only owners finalize a
  shared revision. New revisions copy the latest day rows and preserve prior versions. Day dates
  must remain within the linked trip bounds, and lead trip-date edits cannot exclude saved day dates.
- **Quotation revisions** (Phase 17): enquiries have numbered immutable draft/shared/accepted/rejected/
  expired quotations. Totals use subtotal minus discount plus tax and database constraints enforce
  formula and discount limits. Sharing locks the snapshot; accepted/rejected/expired quotations are
  terminal. New revisions require a fresh validity date and copy prior financial terms. Customer
  approval is recorded manually by owner/manager roles. PDF and email attachment paths use the
  selected versioned snapshot rather than changing legacy quote fields silently.
- **Supplier costing** (Phase 18): owners maintain supplier records; managers can view the directory.
  Draft quotations can include manually entered supplier cost lines. Each line uses the quotation's
  currency, with no automatic FX conversion. Cost-plus markup is applied to summed line totals before
  discount and tax. Cost-line edits invalidate the applied costing, and sharing is blocked until it is
  recalculated. PostgreSQL guards protect cost lines and applied snapshots after sharing. No supplier
  availability, price, reservation or booking confirmation is fetched or inferred.
- Server-side validation: end ≥ start; start required if end given; new or changed start dates
  cannot be in the past (old enquiries stay editable); dates within 3 years; quote > 0 and
  ≤ ₹9,99,99,99,999; quote date not in the future nor before the enquiry. DB check constraints
  back the date order, traveller count, non-negative money and "quote amount ⇔ quote date".
- **Record quote** saves the quote and moves the enquiry to *Quote Shared* only if it is earlier
  in the pipeline (never backwards); timeline + audit (`travel.quote_recorded`).
- **Confirm booking** (travel enquiries only; "Close as won" redirects here): agreed package amount
  (prefilled from an INR quote), trip start/end (end ≥ start, start not in the past, within 3 years),
  travellers, booking date, reference (unique, case-insensitive; generated as `TRVyymm-#####` if
  blank). Runs the shared close-won step with stage *Booking Confirmed* and creates the
  `TravelBooking` (one-to-one with the deal) in the same transaction; audit `travel.booking_confirmed`.
- **Mark trip completed** (only once the trip has started) → booking `completed`, enquiry stage *Trip Completed*.
  A completed trip cannot be cancelled. References starting with `TRV` are reserved for generated ones.
- **Cancel booking** (owner/manager, reason required): booking and deal become `cancelled`; the
  enquiry stays won in history; every payment entry is kept; no new payments can be added.
  Audit `travel.booking_cancelled` + `deal.cancelled`. Refunds are not recorded in v1.
- **Manual hotel reservations** (`HotelReservation`, many per booking) form the hotel portion of the
  booking itinerary. Each stores hotel/vendor, location, room category, room and occupant counts,
  check-in/out, meals, reference number and one of requested/pending/confirmed/cancelled/completed.
  Stays must fit inside the booking dates; check-out is after check-in; rooms are 1–999 and cannot
  exceed occupants; occupants are 1–999 and cannot exceed the booking's traveller count. Owner,
  in-branch manager and the booking's assigned sales staff can create/update them through the same
  lead scope used by the booking. Cancelled/completed rows are read-only and are never deleted.
- **Manual flights, transport and sightseeing** (`ManualTravelService`) appear on the travel
  enquiry. Flight sectors store an airline, optional PNR or reference, route and departure and
  arrival times. Transfers store pickup, drop-off or intercity routes, timing, vendor and optional
  driver. Sightseeing stores the activity and links to a day on the same enquiry and a tour
  package. When the itinerary day has a date, the activity starts on that date in the CRM time
  zone. Passenger counts are 1–999. Staff record vendor confirmation only after receiving it
  independently and entering the vendor reference. The CRM displays availability as unverified.
- Owners, managers in the branch and assigned sales staff use the same lead permissions for
  travel service records. Edits lock the enquiry and check the submitted record version to
  reject stale changes. Statuses are draft, requested, confirmed, cancelled and completed.
  Cancellation requires a reason, preserves recorded details and leaves the row as read-only
  history. Completion requires a confirmed service and its scheduled time to have passed.
- Hotel confirmation provenance is explicit: **Agency recorded — not supplier verified** or
  **Supplier confirmed — recorded manually**. The latter requires a real supplier reference and a
  confirmed/cancelled/completed status, enforced by both form and database constraint. The UI
  states that the CRM performs no availability check and contacts no supplier. Create/update events
  are atomic with audit actions `travel.hotel_reservation_created` and
  `travel.hotel_reservation_updated` (including status history).
- CSV import, travel dashboard views and assistant questions follow in phase 6.

## Authentication and account recovery

- Django session auth (DB sessions), CSRF on every form, logout is POST-only.
- Usernames are case-insensitive (`Lower(username)` unique constraint).
- Passwords: Django PBKDF2, minimum length 10, common/numeric/similarity validators.
- **Login throttling** (`apps/accounts/throttle.py`), stored in PostgreSQL so it works across
  Gunicorn workers with no extra service: 5 failures per username or 30 per IP within 15 min
  → locked for the rest of the window (HTTP 429). While locked, credentials are not checked at all.
  Each attempt's row is inserted *before* the password check and counted, so parallel requests
  cannot exceed the limit; refused attempts are removed so they do not extend the lock. An
  owner's password reset of a staff member also lifts that user's lock.
  `X-Forwarded-For` is only trusted when `CRM_TRUST_X_FORWARDED_FOR=true` (behind bundled Caddy),
  using the right-most entry.
- **Staff recovery:** the Owner clicks *Reset password* → a one-time temporary password is shown
  once (response is `Cache-Control: no-store`, never logged or stored in plain text). The user
  must change it at next login; their old sessions end.
- **Owner recovery:** `python manage.py reset_owner_password <username>` on the server console.
  Shell access to the server is the trust boundary.
- First install: `python manage.py setup_business --business "..." --owner <username>`.

## Audit

`AuditEvent` rows are written with `record_event()` inside the same transaction as the change.
Sensitive keys (`password`, `token`, `secret`, …) are stripped from `changes`.

Phase 1 actions: `setup.completed`, `auth.login`, `auth.password_changed`,
`auth.owner_password_reset_console`, `staff.created`, `staff.updated`, `staff.role_changed`,
`staff.password_reset`, `branch.created`, `branch.updated`, `business.updated`.
Phase 2: `customer.created`, `customer.updated`, `customer.reassigned`, `customer.merged`, `customer.merged_away`
(long text fields such as notes are recorded as “changed”, not copied).
Phase 3: `lead.created`, `lead.updated`, `lead.reassigned`, `travel.quote_recorded`, `pipeline.enabled`,
`pipeline.updated`, `pipeline.default_changed`, `pipeline.stage_added`, `pipeline.stage_updated`.
Phase 5: `deal.won`, `lead.lost`, `lead.reopened`, `payment.recorded`, `payment.voided`, `deal.cancelled`,
`travel.booking_confirmed`, `travel.trip_completed`, `travel.booking_cancelled`.
Phase 19: `travel.hotel_reservation_created`, `travel.hotel_reservation_updated`.
Phase 20: `travel.manual_service_created`, `travel.manual_service_updated`. PNR and reference changes
are marked in the audit without copying their values.
Stage moves, notes, contacts and follow-up changes go to the enquiry timeline (`Activity`), not the audit log.

### Accepted low-sensitivity disclosures (reviewed at the phase 3 boundary)

- A customer's history (owner/manager only) can show earlier branch/assignee names after the
  record moved into the viewer's scope.
- "Merged records" on a customer shows names/phones of records merged into it.
- Staff pages show all branches a visible staff member belongs to.
- Phone lookup reports only a *count* of out-of-scope matches (needed to prevent hidden duplicates).

## Integrations (`apps.integrations`, phases 11–13, in progress)

Started at the user's request to connect external lead sources and services (website form,
WhatsApp, Meta Lead Ads, email, Google Calendar, Razorpay, Tally/Zoho Books, cloud telephony,
travel suppliers, an AI drafting assistant) for Tour & Travel businesses. This directly adds
outbound internet calls to a product whose every other part is deliberately offline/LAN-only
(see "Production security settings" below and `docs/release.md`) — accepted explicitly by the
user ("bhai online offline dono se use ho", 2026-11-28) as a hybrid model: the CRM itself keeps
working fully offline; integrations queue their work locally and only reach out when a
configured provider and a network connection are both present.

**Durable outbox/inbox**, so nothing is sent synchronously from a request and a crash or a
disconnected office does not lose queued work:
- `OutboundTask` — one row per unit of outbound work (send a quotation, sync a calendar event,
  push an accounting entry, …), with `status` (queued → syncing → sent, or failed → needs_attention
  after `max_attempts`), exponential backoff, and a caller-chosen `idempotency_key` so enqueuing
  the same work twice (a retried request, a replayed event) is a no-op, not a duplicate send.
- `InboundEvent` — one row per event a provider delivers (a webhook, a polled pull), with
  `(provider, external_event_id)` unique so an at-least-once delivery is recorded once and
  application-level processing is idempotent, even out of order or after a restart.
- `manage.py process_outbox` claims due tasks and hands them to a provider adapter registered in
  `apps/integrations/adapters.py`. Website intake, WhatsApp, Facebook/Instagram Lead Ads, email,
  Google Calendar and Razorpay adapters exist, but each external service remains gated by its
  configuration and provider account; see `docs/release.md`. An unavailable adapter or missing
  credentials puts a task in `needs_attention` rather than silently losing it or retrying forever.
  Runs every 5 minutes via `innovative-crm-outbox.timer` — the **one** systemd unit in this install
  allowed outbound internet (every other unit, including the app itself, has `IPAddressDeny=any`;
  see `ops/systemd/innovative-crm-outbox.service`).
- A provider accepting a request and the local database recording success are not one distributed
  transaction. If a timeout occurs after remote acceptance, an outbox retry can duplicate the
  external action unless the provider honors a remote idempotency key.

**Implemented: the public website enquiry form** (`apps/integrations/views.py::website_enquiry`,
mounted at `/public/enquiry/`, no login). Needs no provider account, so it works fully offline on
the LAN today; reaching it from the public internet is a separate deployment decision (a port
opened to the office's own public IP with its own certificate, or a small relay service) that is
**not done and will not be done without asking first** — see `docs/release.md`.
- Turned off by default (`IntegrationSettings.website_enabled`); the owner also picks an intake
  branch, since a public submission has no logged-in staff member to choose one.
- Reuses the existing `CustomerForm`/`LeadForm`/`TravelEnquiryForm` and
  `apps.customers.services.create_customer` / `apps.leads.services.create_lead` by building a
  synthetic request for the staff member the lead is routed to — same validation, same audit
  trail, same duplicate handling as a lead typed in by hand, no separate code path to keep correct.
- Duplicate handling: an existing customer (by phone) is reused, not duplicated, and the new
  enquiry goes to their existing salesperson for continuity; a genuinely new customer is routed by
  simple round robin across the intake branch's active sales staff (manager, then owner, if none).
- Spam/abuse: a honeypot field (invisible to a person, present for a bot to fill in) and a
  database-backed per-IP rate limit (`PublicIntakeAttempt`, mirroring the login throttle),
  configurable via `CRM_PUBLIC_INTAKE_MAX_PER_IP` / `CRM_PUBLIC_INTAKE_WINDOW_SECONDS`.
- A first follow-up is scheduled automatically (tomorrow 11:00) so a website lead doesn't go cold
  before anyone notices it.

**Owner-only Integrations screen** (`/integrations/`): turn the website form on/off and pick its
intake branch, see outbox/inbox counts by status, see and retry recent failures.

**Implemented: WhatsApp Business (Meta Cloud API)** (`apps/integrations/providers/whatsapp.py`).
The one file in this entire project allowed to make an outbound network call outside a test (see
`tests/test_offline_assets.py::NETWORK_ALLOWED`), using the standard library (`urllib.request`,
not a new dependency) against the one fixed host `graph.facebook.com`.
- **Outbound**: `send(task)` posts an `OutboundTask`'s payload (`{"to": ..., "text": ...}` or
  `{"to": ..., "template": {"name", "language", "components"}}`) to the Cloud API and returns the
  message id. Needs `WHATSAPP_ACCESS_TOKEN` / `WHATSAPP_PHONE_NUMBER_ID`; without them it raises
  `NotConfigured` and `process_outbox` lands the task as `needs_attention` (no wasted retries).
  Sending a *template* message requires the template to already be **approved** in Meta Business
  Manager — this code cannot invent one.
- **Inbound**: `/public/whatsapp/webhook/` — the GET subscription challenge (checked against
  `WHATSAPP_VERIFY_TOKEN`) and the POST event delivery (checked against `WHATSAPP_APP_SECRET` via
  `X-Hub-Signature-256`; an invalid/missing signature is refused before the payload is parsed).
  Events are deduplicated through the same `InboundEvent` idempotency as everything else. An
  incoming message is matched to a customer by phone and logged on their most recently updated
  open enquiry (`Activity`, kind `contact`); unmatched numbers and delivery-status updates are
  still recorded (visible in the Integrations screen's inbox count) but don't touch a lead.
- **Not done without being asked first**: no real message has been sent, no webhook has been
  registered with Meta, and this endpoint is not reachable from the public internet — Meta's
  servers cannot reach a webhook that only exists on the office LAN. Going live needs real
  `WHATSAPP_*` values in `crm.env` (never in code or git) **and** a public-reachable HTTPS URL for
  the webhook (a deployment decision — see `docs/release.md`).

**Implemented: Razorpay payment links** (`apps/integrations/providers/razorpay.py`), with provider
calls mocked in tests only:
- Disabled by default. `RAZORPAY_ENABLED=true` and all three credentials
  (`RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `RAZORPAY_WEBHOOK_SECRET`) are required before the
  payment-link form or signed webhook is active.
- Staff with access to a sale can queue a positive, two-decimal amount not exceeding its locked
  pending balance after subtracting unpaid/outstanding link reservations under the same deal lock.
  A repeated request for the same amount reuses its outstanding task. Link creation runs through
  the outbox; only Razorpay's hosted page handles card/UPI/bank details. The validated payment URL
  is stored as outbox result data and shown on the lead page.
- `payment_link.paid` webhooks are HMAC-verified over the raw body before parsing, matched to a
  sent link and sale, and checked for currency, captured/paid statuses and exact amount. Duplicate
  events/payments do not add another ledger entry. A mismatch or overpayment is retained as a
  failed inbox event for owner reconciliation; it is never rounded/capped silently.
- Razorpay error response bodies are not copied into task errors/logs because they may echo
  customer data. No live credentials, provider calls, public webhook reachability or provider-side
  verification have been tested. An uncertain create is moved to `needs_attention` instead of
  retried automatically. Only an owner can retry after checking the provider dashboard or release
  a reserved amount after confirming that the link is canceled, expired or was never created; the
  release is audited. The remote-create/local-commit boundary can still yield duplicate links if
  a human retries without first reconciling provider state.

**Still not implemented**: cloud telephony, live travel supplier APIs, and the AI
quotation-drafting assistant. No integration is production-ready solely because its adapter or
mocked tests exist; required provider setup and acceptance evidence are in `docs/release.md`.

## Production security settings (`config/settings/prod.py`)

DEBUG off, `ALLOWED_HOSTS`/`CSRF_TRUSTED_ORIGINS` from env, secure + HTTP-only cookies,
`SECURE_PROXY_SSL_HEADER` for Caddy, SSL redirect, `X-Frame-Options: DENY`, nosniff,
same-origin referrer. `manage.py check --deploy` passes with one intentional warning:

- **HSTS is off by default** (`DJANGO_SECURE_HSTS_SECONDS=0`). On an office LAN with a local CA,
  a broken certificate trust plus HSTS locks every browser out with no click-through. Enable it
  per installation once all client devices trust the local CA.

## Brand palette

Verified on 2026-11-25 by downloading `https://innovativeais.com/` and its first-party
stylesheets (approved by the user) and reading the `:root` custom properties in `/css/style.css`.

| CSS variable (CRM) | Value | Source |
|---|---|---|
| `--brand-primary` | `#085e9d` | `style.css` `--colorPrimary`, `--primary` (also most-used colour on site, 54×) |
| `--brand-primary-dark` | `#064a7a` | `style.css` `--primary-dark` |
| `--brand-primary-light` | `#e6f7ff` | `style.css` `--primary-light` |
| `--brand-ink` | `#090919` | `style.css` `--colorBlack` |
| `--brand-navy` | `#12334d` | most-used dark colour across site CSS (47×) |
| `--brand-gold` | `#dcac1c` | site accent (25×); decorative only — fails text contrast on white |
| `--text` / `--text-muted` / `--surface` / `--border` | `#1e293b` / `#64748b` / `#f8fafc` / `#e2e8f0` | `style.css` `--text-dark`, `--text-muted`, `--surface`, `--border-light` |

Contrast: `#085e9d` on white ≈ 6.8:1 (passes WCAG AA for normal text). The site uses
*Plus Jakarta Sans* and *Poppins* from Google Fonts; the CRM uses the system font stack until
bundling a font locally (OFL licence) is approved. No logo was copied; the CRM uses an original
“iAi” mark.
## Phase 21 travel tracking

Customers have separate visa applications, insurance policies, document records and a consent
record. Open **Travel tracking** from a customer, or **Travel reminders** from the Customers list.
Visa records carry the applicant, passport number and optional passport expiry, type,
destination, submission, appointment and visa expiry. Insurance records carry the policy
number, provider, coverage, premium, currency, coverage dates and policy status.

Staff record application and policy outcomes manually. The reminder queue shows open visa
appointments within seven days and issued visa, active policy and document expiries within
30 days, including overdue records. Expiry dates are inclusive and calculated in the CRM
timezone. Mark an appointment complete to remove its reminder. Staff use the queue in the CRM
and there are no automated customer messages or external visa, insurer or document services.

Tracking uses the customer's home branch and assignment. Owners see all customers, managers
see customers in their assigned branches, and sales staff see their assigned customers.
Enquiry visibility alone grants no travel tracking access. An owner or in-scope manager must
record the customer's affirmative consent before Phase 21 records can be read or written.
Revocation blocks access and reminders while retaining the records. Renewed consent explicitly
includes retained records. A customer holding visa, insurance or document records cannot be
merged away because the records and consent belong to the original customer.

Owners can access documents in scope. Other staff also need the Django permission
`travel.access_travel_documents`, granted to individual users or via a Django group by the
deployment administrator. This controls document creation, references, downloads and reminders,
as well as display of masked passport and policy numbers. In-scope owners and managers with
document access can remove a document. Backup retention is handled separately. Consent changes,
record changes and document operations are audited without copying identifiers or contents.

The upload endpoint accepts a single PDF, PNG or JPEG up to 4 MiB after checking its extension,
declared MIME type and signature. It uses bounded in-memory handling before CSRF parses the
request. The database stores authenticated ciphertext for files, internal references, passport
numbers and policy numbers. Original filenames are discarded. Downloads use authenticated
attachment responses with a generated filename, `nosniff` and `no-store`.

## Phase 22 vendor master and travel vouchers

The existing travel supplier directory is the vendor master for hotels, airlines, transport,
sightseeing and insurance vendors. Owners maintain the directory and managers can view it.
Vendor profiles include internal contacts, GSTIN, contract dates and reference, protected
archive document reference, and settlement terms, currency and accounting reference.
Document files stay in the protected archive and vendor records carry its internal ID.
Traveller-facing contacts are separate from internal contacts. Scoped reservation staff can
link active vendors of the matching type using a name-only selector.

Open **Vouchers** on a manual hotel, flight, transport or sightseeing reservation. Issue requires
a confirmed reservation and an active confirmed trip booking when one exists. The form requires
cancellation terms, accepts a full traveller name list, and can include a shared or final
itinerary from the same enquiry. Every voucher includes the reservation schedule. The printout
distinguishes confirmation received from a supplier and entered by staff from an agency-recorded
reservation with supplier confirmation still unverified. The CRM never checks live availability.
The PDF uses traveller-facing contact fields and omits vendor finance, internal contacts,
protected-archive references and itinerary notes.

The permanent voucher number is derived from the reservation ID with separate `TV-H` and
`TV-S` prefixes for hotels and other services. Reissuing with changed content increments the
version. Identical content keeps the existing version. Issuance serializes on the enquiry and
locks the booking and reservation so stale or concurrent submissions cannot overwrite history.
Issued snapshots and their exact PDF bytes are stored together; PostgreSQL rejects updates and
deletions. The voucher page flags superseded versions and keeps past copies available after a
cancellation. Download and issue access follow the enquiry's existing branch and assignment
scope. The audit log records voucher issuance.

## Phase 23 travel cancellation, refunds and completion

Owners and in-scope managers use **Cancel travel** on the enquiry or booking. Cancelling an
open enquiry closes it as lost and records a distinct travel cancellation. For a booked trip,
the enquiry's original win remains in history and the deal, booking and outstanding manual
hotel and service reservations become cancelled in one transaction. Completed and previously
cancelled reservations keep their recorded outcomes. A cancellation follows the original
enquiry and can be recorded once. The CRM still requires outstanding hosted payment-link
reservations to be resolved before cancellation.

Issued voucher PDFs remain byte-for-byte original. The voucher page identifies historical copies
and the download filename and `X-Voucher-Status` distinguish cancelled or completed copies.
This applies to downloads from the CRM; copies already shared outside it retain their original
content. A cancelled or completed trip cannot issue further vouchers or change its reservations.

The cancellation records the reason, the supplier penalty when known, and a separately assessed
eligible customer refund. Record the applicable amounts from the actual terms; the CRM does
not automatically deduct a supplier penalty from the customer's receipts. A zero eligible
amount records ineligibility. A blank amount leaves assessment open. A positive amount creates
one pending refund, capped at non-void receipts. Only an owner can approve or reject it. An owner
can withdraw approval before a payout is recorded, with a reason. Rejection is a terminal
decision for that refund. After approval, an owner or in-scope manager records the date and
unique reference of a payout completed outside the CRM. Approval does not move money. Phase 23
has no refund API, gateway integration or background payout job.

Gross receipts still come from the original payment entries. Paid refund records reduce net
cash in the payout date range, while approved unpaid refunds appear separately as due.
Cancelled deals have no collectible balance. Completing a trip leaves any remaining balance
collectible. Payment voids are refused when they would leave an outstanding or paid refund above
the remaining receipts. Reports and CSVs retain the original figures alongside the refund and
net cash figures. The migration records legacy travel cancellations from deal history and leaves
their eligibility open for review.

Trip completion uses the confirmed booking dates in the CRM timezone and becomes available
after the confirmed end date. Confirmed reservations must have ended before completion and
are marked complete in the same transaction. Unfulfilled requests and earlier cancellations
remain in the operational history. The transaction records the outcome and its audit event once.

## Phase 24 travel billing and reconciliation

Owners configure the billing profile in **Business settings**. For regular domestic GST,
enter the seller GSTIN, registered address, service accounting code, and applicable combined rate.
Select unregistered billing explicitly when the business does not charge GST. The CRM leaves
existing installations unconfigured until an owner selects a mode. At issue, staff enter the
legally applicable place of supply and the recipient billing details. The CRM uses the seller
GSTIN state and place of supply to choose CGST with SGST/UTGST or IGST. It does not choose a rate
or determine the place of supply from the itinerary. See the
[CBIC GST overview](https://cbic-gst.gov.in/about-gst.html) and
[invoice rules](https://cbic-gst.gov.in/gst-invoice-rules.html).

From the enquiry, an owner or in-scope manager can issue one INR invoice for an accepted
quotation or an existing confirmed or completed booking. If the enquiry has an accepted
quotation, select it as the price source. Accepted quotation tax and any existing booking
amount and currency must match exactly. With a booking-only invoice the booked price is GST
inclusive; its taxable base and tax must resolve exactly to paise. The CRM rejects totals or
equal local GST splits that would require rounding. The invoice issued from a quotation before
booking fixes the total that can be confirmed for that enquiry.

Enter the invoice due date and up to 24 installments, one `YYYY-MM-DD | amount` per line. Dates
must increase and end on the invoice due date. Amounts must add up to the invoice total exactly.
A blank schedule creates one installment. Installments follow the enquiry's booking, including
one created after invoice issue. The invoice snapshots the billing details and takes an
immutable number from a locked April-to-March financial-year series. PostgreSQL blocks updates
and deletes to issued invoices, installments and payment applications. Staff with enquiry access
can view and print the issued invoice; issuance and reconciliation require an owner or manager.
The printable invoice has a signature space. E-invoicing, filing, credit notes, reverse charge,
exports and mixed-rate invoices are outside this workflow.

Reconciliation applies one existing non-void booking payment in full to the oldest outstanding
installments. When a receipt crosses installment boundaries, the CRM saves each exact allocation.
It rejects cross-booking payments, ambiguous receipt references, over-application and any amount
or currency mismatch. Applying the same ledger payment again returns its existing application.
For a Razorpay receipt, reconciliation verifies the matching processed capture and paid
payment-link records already stored locally. Phase 24 creates no payment or provider API call.

Invoice status and outstanding balances derive from the due dates and valid applications.
Voiding a receipt removes its contribution while keeping its application and audit records.
Cancelled trips keep the invoice in history, with no collectible invoice balance. Booking
receipts and refunds still come from the sales ledger; invoice applications are not additional
cash entries. Use the invoice view to identify receipts that are recorded but still unallocated.

## Phase 25 credit notes, refund reconciliation and vendor finance

**Trip finance** is available on travel enquiries, invoices and cancellations. Owners post and
void finance entries. In-scope managers can review the trip position and continue recording
an actual refund payout after owner approval. Finance documents and actions follow enquiry
visibility. The journal is local and uses INR.

- **Credit notes.** An owner can issue one or more printable notes against an issued invoice
  and its recorded cancellation. Each note gets a separate financial-year number and references
  the original invoice and GST components. The CRM rejects over-crediting and fractional-paise
  GST. A void appends a reason and preserves the original number and document. A credit
  supporting an approved or paid refund cannot be voided if doing so would leave the refund
  under-covered. These records do not submit GST returns. See the
  [CBIC credit-note rules](https://cbic-gst.gov.in/pdf/amended-01012022-CGST-Rules-2017-Part-A.pdf#page=62).
- **Refunds.** The existing cancellation assessment creates the refund request. The owner
  approves or rejects it, and staff record the date and reference of the actual payout.
  Approval and payout are capped at original non-void receipts and, for an invoiced cancellation,
  at effective credit. The owner separately reconciles the paid amount and payout reference
  against a unique statement reference. Replays do not create another payout or reconciliation.
  Legacy paid refunds are copied into the journal without creating another cash movement or
  inferring reconciliation. Paid refunds and their evidence are retained as history.
- **Vendors and expenses.** Record a vendor bill with its document number and due date. Record
  an advance or settlement only after the owner verifies the actual movement and its reference.
  Apply an advance to bills for the same trip and vendor. The CRM rejects amounts above the
  remaining bill or advance balance. One recorded advance can be applied across several bills.
  Voiding an erroneous entry reopens the corresponding local balance. Void dependent movements
  before voiding their bill or advance.

The trip profit/loss view uses invoiced taxable revenue less effective taxable credits, vendor
bills at their recorded amounts, and standalone expenses. Payments, advances, settlements and
refunds are cash movements or references and do not become a second expense. Unbilled bookings
contribute zero invoice revenue. Input-tax recovery and currency conversion are outside this
view. A recorded void corrects the local journal and does not reverse money that moved elsewhere.

The enquiry is locked while amounts and source records are checked. PostgreSQL protects issued
credit notes and journal rows from updates and deletions. Submission tokens, unique source
links, bill numbers per vendor and unique payout/statement references prevent duplicate postings.
The workflow does not enqueue exports, send money, or call an accounting or payment provider.

## Phase 26 accounting workflows

Both providers are disabled by default. Owners manage existing sales accounts, service items
and tax mappings on **Integrations → Accounting exports**. An export references one active
issued INR invoice, one provider and an existing mapped party. The invoice/provider pair is
unique and repeats return the existing task. The owner may repair the mapping before file
preparation or a possible external write. Each queued task snapshots the mapping and target.
The durable outbox payload carries no OAuth credentials or customer details.

- **TallyPrime** uses offline XML for one Sales accounting voucher at a time. The worker
  prepares the file, and the owner downloads it and imports it into the named Tally company.
  To reconcile, an owner uploads that company's saved Sales voucher XML. The CRM verifies
  voucher number, date, party, every mapped ledger and exact signed amount. It rejects malformed
  XML, aggregate response reports, and multiple-voucher files. Only the matched master ID and
  a file digest are kept. A different master ID on a replay flags a possible duplicate and
  retains the original match. Tally needs no network connection from the CRM.
- **Zoho Books India** uses OAuth refresh credentials from the environment. The worker checks
  the existing service item and sales-account mapping. It searches for the immutable invoice
  number and adopts a matching draft, or attempts creation once with email disabled. Exact
  amount, currency, tax, item, dates and party mismatches go to **Needs attention**. A durable
  marker is written before creation. Retries after an uncertain result can look up and
  reconcile an existing draft. They cannot submit another creation request.

Neither workflow rewrites the local invoice, posts payments, or creates refund, credit-note,
inventory or customer-master records. A cancellation blocks a new export. If an external
entry already exists, the owner must handle its reversal separately. Customer data and
provider responses are excluded from errors and audit payloads. Accounting files should
travel through an approved private channel.

Verification uses synthetic Tally XML and local Zoho mocks in
`apps/integrations/tests/test_accounting.py`. The tests cover enablement, permissions,
replay, wrong mappings, exact amounts and ambiguous provider writes. Orbit returned Zoho CRM
results, so the wire contracts were checked against the primary Tally and Zoho Books docs.
Postman workspace discovery and simulation were unavailable in this checkout. No tests
contacted a real Zoho Books organization or imported a file into TallyPrime. See the
[Tally XML documentation](https://help.tallysolutions.com/xml-integration/),
[Zoho Books invoices API](https://www.zoho.com/books/api/v3/invoices/) and
[Zoho Books OAuth documentation](https://www.zoho.com/books/api/v3/oauth/).

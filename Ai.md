# Ai.md — Innovative Ai CRM project journal

Rolling log, one entry per phase. No secrets or client records here.

---

## Phase 1 — Foundation, login, roles, branches, staff, audit

**Date:** 2026-11-25
**Status:** Complete (local). Not committed, not pushed. CI workflow written but **not run remotely**.

### Approvals received (user, 2026-11-25)

1. Separate Git repo inside `Innovative Ai CRM/` (the parent Desktop repo and its pending changes were not touched).
2. Fetch `https://innovativeais.com/` for brand colours.
3. Install Python dependencies from PyPI into `.venv`.
4. Create local Postgres role `crm_dev` (CREATEDB) and database `innovative_crm_dev`.
5. Primary demo vertical: mobile showroom.

### Completed

- Project scaffold: Django 5.2.19 LTS, psycopg 3.3.9, settings split (base/dev/test/prod), minimal `.env` loader.
- `organizations`: `Business` singleton (DB check constraint), `Branch` (case-insensitive unique name/code), owner-only settings and branch pages.
- `accounts`: custom `User` with `role` (Owner/Manager/Sales Staff) and `branches`; case-insensitive usernames;
  central permission module (`scope_records`, `visible_staff`, `visible_branches`, `assignable_staff`, `owner_required`);
  DB-backed login throttle (per username + per IP); forced password change after owner reset;
  staff list/search/detail/create/edit/reset-password; last-owner and self-demotion protection with row locking.
- `audit`: `AuditEvent` + `record_event()` (sensitive keys stripped), owner audit history page.
- Management commands: `setup_business`, `reset_owner_password`, `purge_login_attempts`.
- UI: original sidebar layout, login page, accessible form partial (labels, help, errors, `aria-invalid`), visible focus ring, responsive layout, verified brand palette in CSS variables.
- Docs: `README.md`, `docs/architecture.md` (permission matrix, auth/recovery, audit, brand source and values).
- `.claude/agents/crm-reviewer.md` (read-only: Read/Grep/Glob), `.github/workflows/ci.yml` (lint, checks, deploy check, migrations, tests on Postgres 16).

### Files

`pyproject.toml`, `uv.lock`, `.python-version`, `.gitignore`, `.env.example`, `manage.py`, `conftest.py`,
`config/**`, `apps/{accounts,organizations,audit}/**`, `templates/**`, `static/css/app.css`, `static/img/favicon.svg`,
`tests/{test_permission_matrix,test_branch_isolation,test_offline_assets}.py`, `docs/architecture.md`, `README.md`,
`.claude/agents/crm-reviewer.md`, `.github/workflows/ci.yml`, `Ai.md`.
Local only (git-ignored): `.env` (mode 600, random secret key and DB password, never printed).

### Commands run

- `git init -b main` (in the CRM folder only)
- `curl` of `https://innovativeais.com/` + 6 first-party CSS files into the session scratchpad (not in repo)
- `uv python pin 3.13`, `uv add "django>=5.2,<5.3" "psycopg[binary]>=3.2,<3.4"`, `uv add --dev ruff pytest pytest-django`
- `psql … CREATE ROLE crm_dev LOGIN CREATEDB`, `createdb -O crm_dev innovative_crm_dev`
- `manage.py makemigrations / migrate / check / check --deploy (prod settings) / makemigrations --check`
- `ruff check`, `ruff format`, `pytest`
- `runserver 127.0.0.1:8765` briefly for an HTTP smoke check, then stopped

### Test results

- `pytest`: **93 passed** (51-case role×page permission matrix, branch isolation incl. search and direct URL,
  login/throttle/CSRF/logout, staff management, password reset flow, audit hygiene, business singleton,
  offline-asset and no-network-library checks).
- `ruff check` / `ruff format --check`: pass. `manage.py check`: no issues. Migrations consistent.
- `check --deploy` (prod settings): 1 intentional warning, `security.W004` (HSTS off by default for LAN/local-CA safety; documented).
- HTTP smoke on localhost: login 200, CSS 200, anonymous dashboard → 302 login; login HTML has no external URLs.

### Benchmark environment

None yet. Dev machine: Apple M1, 8 GB RAM, macOS 27.2, PostgreSQL 15 (Homebrew), Python 3.13.5.
Not suitable as evidence for the 1,000-user target.

### Reviews

- `crm-reviewer` subagent: file created, but **not available in this session** (custom agents load at session start).
  Review done in the main session instead. Self-review fixes made during the phase:
  (1) throttled login no longer evaluates the bound form (which would have run authentication while locked);
  (2) last-owner validation now runs after locking owner rows, closing a concurrent mutual-demotion race.

### Known issues / limitations

- Per-username lockout lets someone deliberately lock a known username for 15 min (trade-off for brute-force protection).
  Recovery: wait, or `reset_owner_password` (which clears failures for that owner).
- Fonts: system stack; brand fonts (Plus Jakarta Sans / Poppins, OFL) not bundled — needs approval to download.
- CI on Python 3.12 / Postgres 16 is written but unverified until it runs on GitHub (needs push approval).
- GitHub Action versions use major tags; pin to commit SHAs before the release phase.
- Disk on dev machine is 90% full (21 GB free) — relevant for load-test data and release builds.

### Next step

Phase 2 — Customers: normalized phone lookup (Indian numbers), duplicate review, customer profile,
multiple enquiries per customer, branch-scoped customer list/search with pagination and indexes.

---

## Phase 1 addendum — GitHub (2026-11-25)

- User asked to push and share a link. Created **private** repo `NishantGiri581/innovative-ai-crm` with `gh repo create --private`.
- Push of `main` was **rejected**: the GitHub CLI token lacks the `workflow` scope needed to push `.github/workflows/ci.yml`.
  Nothing is on GitHub yet except the empty repo. CI has **not** run remotely.
- Local dev owner account created with `setup_business` (business "Demo Mobiles"); password generated and stored in
  git-ignored `.demo-credentials` (mode 600), never printed. Dev server running on `127.0.0.1:8000` only.

---

## Phase 2 — Customers: lookup, duplicates, profile

**Date:** 2026-11-25
**Status:** Complete (local). Committed locally; push pending the `workflow` token scope.

### Approvals

Covered by the user's message "phase 2 start karo". No new packages, network or services.
Uses PostgreSQL `pg_trgm` (ships with PostgreSQL, trusted extension) — no install.

### Completed

- `apps/customers`: `Customer` model (branch, assignee, normalized phone + alternate phone, email, city, address, notes,
  merge history, one-time `creation_token`), indexes incl. trigram GIN for name/phone search.
- Indian phone normalization (`phone.py`) with display formatting (`+91 98765 43210`).
- Scoped selectors (`customers_for`, `search_customers`, `phone_matches`, `split_by_scope`) — every customer read is scoped.
- Reception "find or add" search on the Customers page; out-of-scope number reported as existence count only.
- Create/edit with duplicate confirmation, idempotent double-submit, branch/assignee validation and tamper resistance.
- Duplicate review + merge (owner/manager, within scope, row-locked, audited, merged record redirects).
- Customer profile with possible-duplicate notice, merged records and per-customer history (owner/manager).
- Owners can be assignees (small showroom case); managers/sales cannot assign to owners.
- Docs: `docs/architecture.md` (customers section, matrix rows, audit actions), new `docs/performance.md`.

### Files

New: `apps/customers/**`, `templates/customers/*.html`, `docs/performance.md`.
Changed: `config/settings/base.py` (apps, `CRM_DEFAULT_COUNTRY_CODE`), `config/urls.py`, `templates/base.html` (nav),
`static/css/app.css`, `apps/accounts/permissions.py` (`assignable_staff` owner rule), `tests/test_branch_isolation.py`,
`docs/architecture.md`, `.gitignore`, `Ai.md`.

### Commands run

`makemigrations customers` (migration regenerated once before any commit to add indexes; dev DB migrated down/up — it had 0 customers),
`migrate`, `ruff check/format`, `manage.py check`, `makemigrations --check`, `pytest`,
query-plan script via `manage.py shell` (50k synthetic rows inside a rolled-back transaction),
curl smoke test against the local dev server as the dev owner.

### Test results

- `pytest`: **151 passed** (58 new: phone normalization, per-role list/detail/edit scope incl. direct URL and POST tampering,
  search formats and scope, duplicate confirmation, out-of-scope count-only, alt-phone duplicates, idempotent double submit,
  merge rules, reassign audit + immediate access change, bounded query count on list).
- Lint, Django checks, migration consistency: pass.
- Live smoke (dev server, owner login): `/`, `/customers/`, search, `/customers/new/`, `/customers/duplicates/`, staff, branches, audit → 200.

### Benchmark environment and results

Dev laptop (Apple M1, 8 GB, PostgreSQL 15 default config), 50k synthetic customers — query-plan evidence only.
Exact phone 8.77 → 0.024 ms, partial phone 7.31 → 2.25 ms, name search 19.1 → 1.47 ms (seq scans removed). Details in
`docs/performance.md`. No load test run.

### Bugs found and fixed during the phase

1. Double-submit returned the duplicate-warning page instead of the first-created customer (token check ran after the duplicate gate). Fixed + test.
2. Search caused seq scans (see performance doc). Fixed.
3. Owner could not assign customers to anyone in a single-owner setup. Fixed + tests.

### Reviews

`crm-reviewer` still not loadable in this session; review done in the main session.

### Known issues

- Sales staff only see customers assigned to them; from phase 3 they will also see customers whose enquiries are assigned to them.
- Merge does not yet move enquiries (none exist until phase 3); the merge service has a marked place for it.
- Out-of-scope phone existence is revealed as a count (needed to prevent hidden duplicates); names/details are never shown.
- Push to GitHub blocked on token scope; CI unverified.

### Next step

Phase 3 — Leads/enquiries: lead creation from a customer, assignment, configurable pipeline stages per vertical
(showroom/coaching/agency), activity timeline.

---

## Milestone added — Tour & Travel industry preset (requested 2026-11-25)

The user asked to add Tour & Travel as an owner-enabled industry preset (travel enquiry fields, quote,
booking confirmation, manual payments with pending balance, CSV batch import, travel dashboard views,
two assistant questions, demo with "Rahul — Goa package for 4, ₹45,000 quote, ₹10,000 advance").
It depends on leads, follow-ups, deal closing, CSV import and the dashboard, which do not exist yet,
so — as the request itself specifies — it is integrated phase by phase instead of being built first:

| Phase | Travel work delivered in that phase |
|---|---|
| 3 Leads | Pipeline + stage model with presets (showroom, coaching, agency, **travel**); owner enables the travel preset; enquiry sources (walk-in, phone, WhatsApp, website, …); linked `TravelEnquiry` record (destination, departure city, tentative dates, travellers, budget, package requirements, itinerary notes, quote amount/currency/date) with server-side validation; "Record quote" action |
| 4 Follow-ups | Next follow-up on travel enquiries; due-today/overdue lists |
| 5 Close Won/Lost | Shared deal-closing service; travel **Confirm Booking** (one booking per lead, DB-enforced, atomic with audit); manual payments; pending balance; cancellation keeps history |
| 6 Dashboard + CSV | Travel dashboard views (new, due, overdue, quotes awaiting response, confirmed, upcoming departures, pending balances); CSV import preview incl. travel enquiries with row errors, duplicate flags and retry-safe batches; scoped exports |
| Assistant | "Which trips depart this week?", "Which active bookings have a pending balance?" |
| 8 Performance | Travel reads/writes in the performance smoke suite; query-count checks on travel pages |
| 10 Demo | `seed_demo` travel agency data + Hinglish travel demo in `docs/demo.md` incl. offline step |

Constraints carried forward: no payment gateway, card data, supplier/hotel APIs, messaging APIs, public web form or
background sync; INR default; decimal money fields; all queries permission-scoped.

---

## Phase 3 — Enquiries, pipelines, Tour & Travel enquiry details (+ phase 1–2 review fixes)

**Date:** 2026-11-25
**Status:** Implemented and tested locally; committed locally. Push still blocked (token lacks `workflow` scope).

### Approvals

User message (2026-11-25): add the Tour & Travel preset per the pasted spec, then start phase 3. No new packages,
network or services were needed. GitHub push remains pending on the user refreshing the token scope.

### Completed

- **crm-reviewer** (now loadable) reviewed phases 1–2: no blockers, 5 important + 7 nits. Fixed:
  stale/merged customer edits (version check + row lock + update only form fields); parallel-login throttle bypass
  (attempt row inserted before password check); owner reset now lifts lockout; Back-button token reuse no longer
  drops a new customer (`never_cache` + content check + fresh token); owner list/duplicate-review performance
  (recency index, SQL-paginated UNION); wrong "registered elsewhere" count under filters; merge requires a shared phone,
  uses strict scope, audits both records; merged-into-out-of-scope redirect; IntegrityError → form error on
  concurrent staff/branch creation. Low-sensitivity disclosures documented as accepted (architecture.md).
  Deferred: `CRM_TRUST_X_FORWARDED_FOR=true` + Gunicorn bound to localhost — goes into phase 7 ops files.
- `apps/leads`: Pipeline/Stage with presets (showroom, coaching, agency, travel), owner pipeline settings
  (enable preset, rename/reorder/add/switch off stages, default, on/off), Lead with sources incl. walk-in/phone/
  WhatsApp/website, Activity timeline, list with filters, pipeline board, detail with stage move/notes/reassign, edit.
- `apps/travel`: `TravelEnquiry` linked record with server-side date/amount validation + DB constraints; Record quote.
- Shared `apps/accounts/assignment.py` (branch/assignee rules) used by customers and leads.
- Customers: profile lists scoped enquiries with "New enquiry" per active pipeline; merge moves enquiries.
- `setup_business` creates the default pipeline; data migration gives existing installs one.

### Migrations

`organizations.0002_alter_business_vertical` (adds "travel"), `customers.0002_customer_customer_recent_idx`,
`leads.0001_initial`, `leads.0002_default_pipeline_for_existing_business` (data), `leads.0003_lead_lead_status_recent_idx`,
`travel.0001_initial`. All applied to the dev DB.

### Commands run

`makemigrations`/`migrate`, `ruff check/format`, `manage.py check`, `makemigrations --check`, `pytest`,
query-plan scripts via `manage.py shell` (50k customers + 50k travel leads, rolled back), curl smoke as dev owner.

### Test results

- `pytest`: **240 passed** (89 new). Covers: enquiry create/scope/tamper/idempotency; out-of-scope pages and POST actions
  → 404; won/lost/other-pipeline/inactive stage moves refused; notes; reassign rules and audit; stale edit refusal;
  merge moves enquiries; board scoping; query-count bounds; owner-only pipeline settings; travel preset stages and
  idempotent enable; travel enquiry → requirements → **₹45,000 quote** → follow-up; invalid dates/amounts/currency;
  DB constraints; quote on non-travel/out-of-scope leads refused; showroom workflow unaffected with travel enabled;
  review-fix regression tests (stale/merged edit, throttle concurrency model, reset lifts lock, token reuse, no-store).
- Lint, Django checks, migration consistency: pass. Live smoke (owner): dashboard, customers, enquiries, board,
  pipelines, duplicates → 200.

### Benchmark environment and results

Dev laptop (Apple M1, 8 GB, PostgreSQL 15 default). Query plans only — see `docs/performance.md`:
owner customer list 9.58 → 0.21 ms; enquiry phone search 183.7 → 4.35 ms; board stage cards 150.3 → 6.07 ms.
No load test run.

### Travel milestone progress

Done in phase 3: preset + owner enable, stages, sources, linked travel record, validation, quote recording, tests.
Not yet (by plan): next follow-up (phase 4), Confirm Booking + payments + cancellation (phase 5), CSV import,
travel dashboard views and scoped exports (phase 6), assistant questions, perf smoke, seed_demo + travel demo doc.

### Known issues

- Push/CI unverified (token scope).
- Browser smoke test for the main workflow not yet added (needs Playwright — will ask for approval before installing).
- Board shows the newest 12 cards per stage with a "View all" link (by design).

### Next step

Phase 4 — Follow-ups: due today / overdue lists, completion with notes, next follow-up, call logging; travel
"next follow-up" on enquiries.

---

## Phase 3 boundary review fixes + CI/CD (2026-11-25)

- **crm-reviewer (phase 3):** 1 blocker, 3 important, several nits. Fixed:
  - Blocker: customers visible only via an enquiry could be edited/reassigned → edits, merge, duplicate review and
    customer history now use the strict scope `customers_owned_by`; Edit button hidden otherwise.
  - Travel date limit crashed on 29 February → uses `timedelta(days=365*3)`.
  - Stage switch-off vs concurrent move/create → pipeline + stages locked on edit; moves/creates `FOR SHARE` the stage.
  - Enquiry created on a customer being merged → customer share-locked and re-checked in `create_lead`.
  - Nits: stage order numbers unique and before Won/Lost, Won/Lost positions fixed; pipeline row lock for add stage,
    default and on/off; concurrent preset enable handled; `travellers <= 999` DB constraint (`travel.0002`);
    quote date not before the enquiry; data migration uses a frozen copy of presets; dead `register_failure` removed;
    stray empty curl cookie file `-b` (committed in the phase 3 commit, no cookies inside) removed.
  - Not changed (decided): closed enquiries stay editable until phase 5 defines booking amounts.
- Tests: **254 passed** (+14). Lint, checks, migrations consistent.
- **CI/CD files:** `ci.yml` (now also `workflow_dispatch`/`workflow_call`), new `release.yml` (tag `vX.Y.Z` → CI →
  offline bundle → checksum verify → artifact → **draft** release; never deploys), `ops/scripts/build_release.sh`,
  `ops/scripts/third_party_notices.py`, `docs/release.md`. Version set to 0.3.0.
  Local bundle build verified: 5 runtime wheels for Linux cp312, hashed requirements, notices, `SHA256SUMS`.
  **Not verified:** any GitHub Actions run (push blocked: token lacks `workflow` scope; device-flow authorization
  requested from the user), offline install from the bundle on Ubuntu.

### GitHub CI/CD — first remote runs (2026-11-25)

- User authorized the `workflow` scope (device flow). Pushed `main` to private repo
  https://github.com/NishantGiri581/innovative-ai-crm
- **CI** run 45672124512 (push to `main`, ubuntu-24.04, Python 3.12, PostgreSQL 16): **success** in ~51 s —
  lint, Django checks, deploy checks (prod settings), migration consistency, migrations, **254 tests passed**.
- **Release dry run** (manual `workflow_dispatch`) run 45672389873: **success** — CI re-run, bundle built,
  `sha256sum -c` passed, artifact `innovative-ai-crm-0.3.0` (12.1 MB) uploaded. No tag pushed, no release created.
- Still unverified: tag-triggered draft release (needs an approved tag), offline install on Ubuntu, browser smoke test.
- Cost: GitHub Actions minutes on the free private-repo allowance; no billing configured.

---

## Phase 4 — Follow-ups

**Date:** 2026-11-25
**Status:** Implemented and tested locally; pushed to GitHub (CI result below). Tag `v0.3.0` deferred by the user.

### Approvals

User (2026-11-25): "phase 4 start karo, tag baad mein". No new packages, services or network.

### Completed

- `apps/followups`: `FollowUp` model (one pending per enquiry, DB-enforced), buckets overdue / due today / next 7 days /
  done today in local time, scoped list with tabs and branch/staff filters, schedule/reschedule, cancel,
  **record call/contact** (channel, outcome, notes) that completes the pending follow-up and sets the next one,
  double-submit/stale guard (`pending_id`), closed enquiries cannot get new follow-ups.
- Enquiry create page: optional first follow-up (travel requirement "next follow-up" covered).
- Reassigning an enquiry moves its pending follow-up to the new branch/assignee.
- Dashboard is now a work queue for every role (overdue, due today, done today, open enquiries + top lists).
- New `Activity` kinds: contact, follow-up scheduled, follow-up cancelled (timeline rendering).

### Migrations

`leads.0004_alter_activity_kind` (choices only), `followups.0001_initial`.

### Test results

- `pytest`: **283 passed** (+29: buckets/day boundaries, due labels, scope of list/filters/actions, reschedule,
  contact + next, double submit with and without a pending follow-up, invalid/garbage dates, outcome required,
  cancel, DB uniqueness, closed enquiries, reassignment sync, travel enquiry with next follow-up, dashboard scope,
  query-count bounds, lead page card). Lint, checks, migrations: pass.
- Live smoke (owner): dashboard and all four follow-up tabs → 200.

### Benchmark (query plans only, dev laptop)

See `docs/performance.md` (phase 4): lists 0.26–11.2 ms, counts 4.3–15.7 ms at 50k enquiries / 100k follow-ups.

### Travel milestone progress

Done: next follow-up on travel enquiries, due today/overdue views. Next: Confirm Booking, payments, cancellation (phase 5).

### Next step

Phase 5 — Close Won/Lost with atomic deal + audit and DB-enforced single deal per enquiry; travel Confirm Booking,
manual payments with pending balance, booking cancellation with preserved history; closing cancels the pending follow-up.

### Phase 4 boundary review fixes (2026-11-25)

crm-reviewer: no blockers, 2 important, 6 nits — all fixed:
- Reassign now moves **all** follow-ups of the enquiry (history too), so previous owners no longer see the customer in
  "Done today"/dashboard; `completed_by` keeps who did the work. Tested across branches.
- Schedule/reschedule, contact and cancel carry the enquiry version and refuse stale/repeated forms (no silent
  overwrite or cancel of a newer follow-up; no duplicate contact on closed enquiries).
- Timeline shows labels (WhatsApp, No answer); unique HTML ids on the lead page; datetime input accepts seconds;
  create page validates all forms so every error shows at once; `day_start` correct where midnight is skipped by DST
  (found a real bug while testing: `astimezone()` to the same zone is a no-op — fixed with a UTC round-trip).
- Tests: **292 passed** (+9).

---

## Phase 5 — Close won/lost, deals, payments, Tour & Travel bookings

**Date:** 2026-11-26
**Status:** Implemented and tested locally (review pending at the time of this entry). User instruction: stop after phase 5.

### Approvals

User (2026-11-25): proceed with phase 5 after phase 4; "phase 5 ke baad ruk jana" (stop after phase 5).
No new packages, services or network.

### Completed

- `apps/sales`: `Deal` (one per enquiry, DB-enforced), `Payment` (manual entries, void instead of delete, token
  idempotency), close won (atomic: deal + stage + status + follow-up cancel + timeline + audit), close lost with reason,
  reopen lost (owner/manager), record payment (overpayment and cancelled-deal checks under lock), void payment
  (owner/manager), Indian money formatting.
- `apps/travel`: `TravelBooking` (one per deal), Confirm Booking reusing the shared close-won step, mark trip completed,
  cancel booking (owner/manager) preserving booking, deal and payments; reference unique (auto-generated if blank).
- Enquiry page: close card (won / confirm booking / lost / reopen), sale or booking card with amount, received,
  pending, payment history (void rows struck through), payment form, booking actions; timeline entries for all events.

### Migrations

`leads.0005_alter_activity_kind`, `sales.0001_initial`, `travel.0003_travelbooking`.

### Test results

- `pytest`: **344 passed** (+52). Includes **real two-connection concurrency tests** (close won and confirm booking:
  exactly one deal/booking, the other request gets "already closed"), the Rahul flow
  (enquiry → ₹45,000 quote → follow-up → booking → **₹10,000 advance → ₹35,000 pending**), repeat submits, DB uniqueness,
  invalid dates/amounts, stale forms, lost/reopen rules, void history, cancelled booking keeps payments and blocks new
  ones, other-branch/other-staff 404s for booking pages, payments and voids, showroom customer → sale → payment flow.
- Found by tests and fixed: lead page crashed after a booking was cancelled/completed (template filter argument on a
  missing key).

### Travel milestone progress

Done: Confirm Booking, payments, pending balance, cancellation history. Remaining: CSV import, travel dashboard views,
scoped exports, assistant questions (phase 6), perf smoke (phase 8), seed_demo + travel demo (phase 10).

### Next step

Stopped after phase 5 as instructed. Phase 6 (owner dashboard, CSV import/export, travel dashboard views, offline
assistant) awaits the user's go-ahead.

### Phase 5 boundary review fixes (2026-11-26)

crm-reviewer: no blockers, no permission leaks; 4 important + nits. All fixed. Decisions taken (user may change):
- **Closed-enquiry edit rule:** sales cannot edit won/lost enquiries; owners/managers can edit source and
  "looking for" only — on won enquiries expected value and trip details are locked (deal/booking is the truth).
- **Non-travel sale corrections:** owner/manager can correct the amount (audited, not below received) and cancel a
  sale (reason; deal + payments kept).
- Lock order unified (enquiry → deal → booking/payment) to remove a payment-vs-cancel deadlock; `select_for_update`
  no longer locks joined rows implicitly.
- Customer merge now also moves deals (`Deal.customer`), audited as `moved_sales`.
- Nits: precise IntegrityError handling for booking references; correct message after a concurrent "lost";
  payment token bound to the deal and leftover IntegrityError → clean error; trip completion only after start and
  completed trips not cancellable; `TRV…` references reserved; destination fallback truncated; formatted overpayment
  message; reopen version check; lead page select_related for deal users.
- Rule recorded: reassigning a won enquiry moves visibility, not sales credit (`Deal.branch/assigned_to`).
- New tests (+13), incl. **two-connection tests**: concurrent payments cannot exceed pending; payment racing a
  booking cancel finishes without deadlock. **357 passed.**

---

## Demo data (2026-11-26)

User asked for sample data to explore the CRM, then to start the next phase.
- New `manage.py seed_demo` (original phase 10 item, delivered early): fictional showroom + travel business, 3 branches,
  2 managers + 3 sales staff, 26 customers, 26 enquiries in every state, follow-ups overdue/today/upcoming/done,
  6 sales, 4 bookings (one cancelled with its payment kept), 7 payments. Created through the real services, so
  timelines and audit history are populated. Phones are a fictional `+91900000xxxx` block.
- Safety: runs only with DEBUG or `CRM_ALLOW_DEMO_SEED=true`; refuses if any customer exists; `--reset` flushes the
  whole DB and requires typing the business name (or `--yes`). Demo passwords are random and written to the
  git-ignored `.demo-credentials` (mode 600), never printed. Credentials path is a setting so tests never touch it.
- Run on the local dev DB (it had only the owner and business): "Demo Mobiles" renamed "Demo Mobiles & Holidays";
  owner login unchanged. Dashboard now shows 5 overdue, 5 due today, 1 done today, 17 open enquiries.
- Tests: +4 (`test_seed_demo.py`): data consistency, refuses on existing customers, disabled outside demo env,
  `--reset` repeatable. Suite: **361 passed**.

---

## Phase 6 — Business dashboard, travel views, CSV import/export, offline assistant

**Date:** 2026-11-26
**Status:** Implemented and tested locally; review pending at the time of this entry.

### Approvals

User (2026-11-26): "sample demo data daal do … and phase start karo". No new packages, services or network.

### Completed

- `apps/reports`: owner/manager dashboard with bounded date range, branch and staff filters; new/won/lost, win rate,
  open, sales value (cancelled excluded), received, pending; tables by branch/staff/source; stage funnels; Tour & Travel
  views (new, quotes awaiting response, confirmed bookings, upcoming departures, pending balances, follow-ups).
  CSV exports (enquiries, sales): scoped, streamed, 50k cap, formula escaping, audited.
- `apps/imports`: CSV preview with row-level errors and duplicate flags, confirm once (batch lock, deterministic tokens,
  same-file block), travel rows validated with the travel form, rows deleted after import, audit.
- `apps/assistant`: rule-based offline assistant with six questions incl. "Which trips depart this week?" and
  "Which active bookings have a pending balance?", keyword matching, rule shown with each answer.
- `with_balance` rewritten with a correlated subquery so pending can be filtered and summed;
  `record_scope_q` (join-based form of `scope_records`) for heavy report queries.
- Sidebar: Assistant (all), Reports + Import CSV (owner/manager).

### Migrations

`imports.0001_initial`.

### Test results

- `pytest`: **413 passed** (+52; 409 was a miscount corrected after review): owner dashboard shows **₹35,000 pending** for the Goa booking, scope/filters for
  managers, sales 403, cancelled excluded, range validation, query bounds; export scope + formula escaping + audit;
  import validation (9 kinds of row problems), confirm + retry + same-file block, **two-connection concurrent confirm
  imports once**, bad files/encoding/size, permissions; assistant scoping, both travel questions, keyword matching,
  read-only, query bounds. Live smoke on seeded demo data: dashboard, exports, assistant, import pages → 200.

### Benchmark

See `docs/performance.md` (phase 6): manager travel views 1,299 → 168 ms after fixing a nested-subquery plan.


### Phase 6 boundary review fixes (2026-11-26)

crm-reviewer: no permission leaks, no blockers; 6 important + nits. All fixed:
- Import reads CSV by position (`csv.reader`): blank/duplicate header cells can no longer shift values; duplicate column
  names (after aliases) are rejected; extra cells ignored.
- Import validates name/city/notes length and email format per row (no DataError 500 at confirm); over-long
  "looking for" is flagged before being shortened.
- Discard is an atomic conditional update (cannot overwrite a batch confirmed meanwhile); audited.
- Partial unique index `import_file_confirmed_once`: two batches of the same file confirmed at the same moment import
  once (two-connection test).
- Validation batched: **2,000-row travel file — preview 5.1 s / 8,995 queries → 0.5 s / 5 queries; confirm
  5.7 s → 1.1 s / 19 queries** (bulk inserts; per-row ModelForm constraint queries removed — DB still enforces them).
- `seed_demo --reset` refuses when non-demo customers exist (needs `--i-know-this-is-real-data`); credentials file is
  written only after the data commits and is created with 0600.
- Nits: stale preview purge command (`purge_import_previews`, 7 days); assistant whole-word weighted matching and
  GET-only; exports refuse invalid filters; staff filter includes inactive staff; by-staff rows use full names and add up
  to the summary; labels "(all time)" / "(incl. later-cancelled sales)"; quote currency column in export; formula
  escaping also covers leading spaces, newline and full-width `＝＋－＠`; `record_scope_q` docstring corrected.
- Tests: **440 passed** locally and in GitHub CI (+27) incl. `record_scope_q` ≡ `scope_records` for every role and inactive users.

---

## Phase 7 — Offline installation, operations, backups, upgrades

**Date:** 2026-11-26
**Status:** Complete; committed locally, not pushed. Boundary review done and fixed; Docker acceptance test passed.

### Completed

- `ops/scripts`: `build_release.sh` (offline bundle: app + wheels resolved for Python 3.12 + SHA256SUMS + release
  notes + third-party notices), `install.sh` (Ubuntu 24.04, no internet: PostgreSQL 16 local, venv from bundled wheels,
  `crm.env` secrets 0600, systemd units, Caddy), `upgrade.sh` (DB backup → migrate → `current` symlink switch (`ln -sfn`) →
  health check, rollback on failure), `backup.sh` (GPG-encrypted `pg_dump` + `crm.env`, checksum, retention),
  `restore.sh` (`--verify` into a scratch DB, `--into-live` with the previous DB kept), `manage.sh`, `smoke_check.sh`.
- `ops/systemd`: app service (Gunicorn on 127.0.0.1:8001), daily backup and maintenance timers.
- `ops/caddy/Caddyfile.template`: LAN HTTPS with Caddy's local CA (`tls internal`), HSTS off by default.
- `config/health.py`: `/healthz` (DB check, "ok"/"error" only). Prod: `CRM_TRUST_X_FORWARDED_FOR=true` behind Caddy
  (deferred from phase 3), `STATIC_ROOT` from env, `/healthz` exempt from the HTTPS redirect.
- `docs/installation.md` (supported versions, hardware, UPS, install, device trust per OS, backups, upgrades,
  operations), `docs/release.md`.
- `ops/test`: Docker acceptance test on Ubuntu 24.04 with `--network none`: install, owner setup, HTTPS via Caddy,
  login, loopback-only listeners, seed_demo refused, encrypted backup, restore verify, upgrade, failed-upgrade rollback.

### Bugs found by the Docker test (fixed)

- Bundle missing `typing-extensions` (wheels resolved for the host Python); macOS xattrs in tarballs; captured steps
  could fail silently (`inherit_errexit`); folder permissions; sudo host lookup.
- HTTPS smoke check forced `Host: localhost` and depended on LAN DNS + the system trust store: now uses the real host
  name, connects to this server (`--resolve`, `CRM_SMOKE_IP`), and verifies against Caddy's root CA.
- `restore.sh`: postgres could not read the dump inside root's 0700 work dir; the dump is now streamed to
  `pg_restore` by root (and is no longer chmod 0644).

### Phase 7 boundary review fixes (2026-11-26)

crm-reviewer: 3 blockers, 7 important, nits. Fixed:
- B1 every upgrade rolled back: direct-mode smoke check asked Gunicorn for `/static/` (404). Now checks the
  active static folder on disk and that a non-app user can read it (confirmed by Docker run 4 before the fix).
- B2 restore could not read the dump (fixed earlier, streamed via stdin).
- B3 Caddy's user could not read static files under `/var/lib/innovative-crm` (0750): static now in
  `/var/lib/innovative-crm-static/<version>` (0755) with a `current` symlink; prod `STATIC_ROOT` =
  `DJANGO_STATIC_BASE/<release folder>`.
- I1 backup now taken after the CRM stops; I2 rollback switches static with the code (no manifest mismatch);
  I3 rollback also on INT/TERM/HUP, docs say run in tmux; I4 `flock` serialises backup/restore/upgrade, live
  restore stops timer jobs, terminates other DB sessions, puts the previous DB back on any failure; I5 owner
  password via stdin; I6 install re-runnable until an `installed` marker is written, leftover release folders
  replaced; I7 Docker test assertions can now fail (+ static readability, downgrade, static rollback checks).
- Nits: atomic symlink switch (`mv -T`), rollback restores previous units, downgrades refused, newer-release
  backups refused for live restore, safety backup mandatory (rollback passes `--no-safety-backup`), backups
  written as `.part`, `--init` needs a folder, host-name validation, existing Caddyfile saved, systemd
  hardening incl. `IPAddressDeny=any`/`IPAddressAllow=localhost`, no Gunicorn access log (personal data),
  `grep`→exact `awk` match for SHA256SUMS, docs (crm.env recovery, backup checks, release.md), libpq/OpenSSL
  in third-party notices.
- Deferred: Caddy admin API on a Unix socket; unit hardening is checked only with `systemd-analyze verify`
  (container has no systemd), so it needs one start on a real Ubuntu 24.04 server.

### Test results

- `pytest`: **442 passed** locally at the phase 7 boundary.
- Docker offline acceptance test (`ops/test/run_docker_test.sh`, Ubuntu 24.04 amd64, `--network none`):
  **ALL PASSED** (run 8, 2026-11-26): install, owner setup, HTTPS via Caddy local CA, smoke check, static files
  readable by other users / app data not, login, loopback-only ports, seed_demo refused, encrypted backup,
  restore verify + wrong passphrase, live restore, upgrade 0.7.0 → 0.7.1 with session kept, downgrade refused,
  failing-migration upgrade 0.7.2 rolled back (code, static, DB) with data intact, systemd units verified.
- Bugs found by runs 4–8 after the review (all fixed): upgrade static check (B1, confirmed); Caddy started by
  the container fallback inherited the ops lock (next backup hung); test fixture built the broken migration with
  a bad parent (`xargs basename` argument order on macOS); **rollback restore always failed** — the ERR trap
  fired inside `MANAGE_RELEASE="$NEW" manage migrate`, so `restore.sh` inherited `MANAGE_RELEASE` and re-ran the
  failing migration. The test now fails if the rollback restore fails or the upgrade fails for the wrong reason.
- Not verified here: systemd hardening under a real systemd (container has none) — needs one start on Ubuntu.
- **Status:** Phase 7 complete (local commits, not pushed).

---

## Phase 8 — Performance: representative data, query bounds, load test kit

**Date:** 2026-11-26
**Status:** Complete for the laptop scope; committed locally, not pushed. 1,000-user target still needs a reference server.

### Approvals

User (2026-11-26): k6 via the `grafana/k6` Docker image (nothing added to the CRM bundle); laptop/Docker only for
now (no reference server); then "500 tak hi karo" (cap at 500), then "abhi user add mat karo aur next phase work karo"
— the run was stopped after the 100-user level.

### Completed

- `manage.py generate_load_data`: repeatable fictional dataset (default 50,000 customers, 24 months; ~57k travel
  enquiries, ~100k follow-ups, ~11k deals/bookings, ~21k payments, ~208k timeline entries in ~76 s on the M1).
  Guards: DEBUG or `CRM_ALLOW_DEMO_SEED`, and only a completely empty database (no business/branches/staff).
  Password from `CRM_LOAD_PASSWORD` or `--password-stdin` (prompt on a terminal); never printed or stored.
- `manage.py perf_profile`: median page time / query count / SQL time per role, over HTTPS (works with prod
  settings); same guard.
- `tests/test_performance_smoke.py` (+ `tests/test_load_generator.py`): generated data (1,500 customers), per-role
  query bounds on every main page and the travel pages, with a check that list pages are full (20+ rows) so the
  bounds mean something; travel write flow quote → contact + next follow-up → confirm booking → payment asserted
  by effect; guards, password, auto-timestamp restore and perf_profile tested.
- `loadtests/`: k6 user journey (one distinct login per virtual user, reads + ~15% writes, 3–10 s think time,
  thresholds), `run_local.sh` (arm64 bundle, real `install.sh` in Ubuntu 24.04 on an internal Docker network with
  no internet, data generation, k6 at each level, CPU/RAM sampling, summary), README incl. the reference-server
  procedure.
- Ops: `CRM_BUNDLE_ARCH=aarch64` for load-test bundles only (output in `dist/aarch64/`, `ARCH` marker that
  `install.sh` refuses on another CPU; customer bundle unchanged except the marker); Dockerfile `TARGET_PLATFORM`;
  login throttle limits env-configurable (defaults unchanged); `loadtests/` excluded from bundles.

### Profiling (50,000 customers, in-process, M1 laptop)

Every page under 80 ms except the owner business dashboard incl. travel views (236 ms, 33 queries, none over
22 ms; phase 6's 457 ms was an artefact of all rows being "now"). Query counts do not grow with data. Details in
`docs/performance.md`. No code change needed.

### Review (crm-reviewer) — no blockers, 6 important, 9 nits, all fixed

One login per VU (was ~9 sessions per user + all writes on the same top row); per-IP login limit raised on the
test install only; generator refuses any non-empty install; perf_profile over HTTPS + tests; full-page assertion
in the smoke suite; arch-marked bundles. Nits: ordered timestamps, lost-reason labels, cancelled booking stage,
password never on command lines, cleanup stops helpers, loadtests/ out of the bundle, extra tests.

### Bugs found while running the kit (fixed)

- Container-fallback restart started Gunicorn before the old one released port 8001 (silent failure).
- k6 resets cookies every iteration by default: the first 50-VU run was 90% login-page responses — discarded;
  `noCookiesReset` + checks that fail on the login page.
- psycopg-binary 3.3 ARM64 wheels are `manylinux_2_28` only (aarch64 builds accept it).
- A first full run at 1,000 VUs (against a removed server) drove the 8 GB laptop into swap (load 20+): the reason
  for the 500 cap.

### Test results

- `pytest`: **469 passed**. One unexplained failure of `test_wrong_password_shows_generic_error` happened once
  during the swap episode; passed in isolation and in the next full run.
- Docker offline install test: **passed** (run 9, after the lib.sh changes).
- Load test (laptop, not capacity evidence; details in `docs/performance.md`): **50 users** — 0% failed, read
  p95 103 ms, write p95 80 ms; **100 users** — 0% failed, read p95 91 ms, write p95 78 ms, server CPU ~50% of 4 cores.
  Stopped at 100 on the user's instruction; 250/500/1,000 not run. 3 of 529 writes rejected by app form checks
  (message not captured) — open item.
- **Status:** Phase 8 complete for the laptop scope. Open: the 1,000-user target needs a reference server.

---

## Phase 9 — Release readiness: CI/CD hardening, full licence notices

**Date:** 2026-11-27
**Status:** Implemented and reviewed; committed locally, not pushed.

### Approvals

Continuation of phase 8/9 work under existing approvals (no new packages or network calls added to the shipped
product; `pip`/action downloads happen only at build/CI time, as before).

### Completed

- GitHub Actions in `ci.yml` and `release.yml` pinned to commit SHAs with the exact version in a comment
  (e.g. `# v4.4.0`, not a moving major tag).
- `release.yml` split into four jobs: `test` → `build` (builds the bundle once, read-only token,
  `persist-credentials: false`) → `acceptance` (offline install test of **that exact bundle**, via a new
  `CRM_BUNDLE_A` override in `run_docker_test.sh`) → `publish` (tags only, `contents: write` isolated to this
  job, gated by a `release` GitHub Environment for required reviewers). `pip` (used to download wheels) pinned
  to an exact version.
- `ops/scripts/third_party_notices.py` rewritten: full licence texts for every bundled package AND every native
  library inside binary wheels (psycopg-binary's bundled libpq, OpenSSL 3, MIT Kerberos ×4, com_err, Cyrus SASL,
  OpenLDAP ×2 — 14 `.so` files), using the real upstream NOTICE/COPYRIGHT files (`ops/licenses/`), not SPDX
  templates. Adds the GPL-3.0 text whenever an LGPL-3.0 package ships (LGPL-3.0 §4(b)) and a written
  source-availability statement for the LGPL-2.1 libraries (§6). Per-package licence allowlist (vague trove
  classifiers and LGPL are reviewed per package, not globally); a required-soname check so a future OpenSSL/libssl
  major-version bump can't inherit today's licence label unreviewed. The build fails closed on anything
  unreviewed — no more "REVIEW" warnings that still let the build through.
- `docs/release.md`: release checklist and pipeline description updated to match; known pipeline gaps (no
  dependency vulnerability scan, no SBOM, unsigned checksums, unprotected tags, floating service-image tags)
  recorded as open recommendations, not blockers.
- `tests/test_third_party_notices.py`: 10 tests on small fake wheels — full texts + native libs included, GPL-3.0
  pulled in by LGPL-3.0, refused for an unreviewed licence / missing licence file / unreviewed native lib /
  wrong-major-version soname / LGPL not pre-approved for an arbitrary package, classifier fallback, top-level
  `LICENSE` file found, every vendored text file actually exists.

### Review (crm-reviewer) — no blockers, 4 important, 8 nits, all fixed

I1 notices claimed "full" while 3 native libraries were link-only (now vendored in full). I2 LGPL obligations
incomplete (GPL-3.0 text + LGPL-2.1 source statement added). I3 the `contents: write` token was exposed to the
whole `build` job incl. an unpinned `pip` (split into a separate `publish` job with no third-party code; pip
pinned). I4 the acceptance test tested a different bundle than the one that would ship (now tests the exact
build-job artifact). Nits: exact-version comments, real upstream copyright files (not SPDX template years),
per-package licence allowlist, required-soname check, clearer error on a wheel with no METADATA, CI concurrency
group per calling workflow, more test coverage. Verified OK by the reviewer: release gating, token scoping (bar
I3), SHA pin consistency, runner suitability of the Docker test, `build_release.sh` behaviour, offline guarantee.

### Test results

- `pytest`: **479 passed** (+10 licence-gate tests since phase 8's 469).
- Generated `THIRD_PARTY_NOTICES.md` checked against the real bundled wheels (0.7.0): no warnings, every claim
  in the file verified true (full texts present, GPL-3.0 and the LGPL-2.1 source note both appear).
- Docker offline install test and the full load test were not re-run in this phase (no code touching the
  install/upgrade/backup scripts or the app changed).

### Next step

Phase 10 — Demo: `docs/demo.md` walkthrough of the Tour & Travel demo (Hinglish, incl. an offline step), using
the `seed_demo` data already delivered in phase 6.

---

## Phase 10 — Demo: live walkthrough script

**Date:** 2026-11-27
**Status:** Implemented; committed locally, not pushed. This is the last of the 10 planned phases.

### Approvals

User: "haan shuru karo" (go ahead) after confirming only 1 phase (10) was left.

### Completed

- `docs/demo.md`: a step-by-step, Hinglish live-demo script built on the fictional data `seed_demo` (phase 6)
  already generates (26 customers, 26 enquiries across the Showroom and Tour & Travel presets, 6 sales, 4
  bookings, 7 payments, 18 follow-ups). Every customer name, product, destination and amount quoted in the doc
  was verified against a real `seed_demo` run on a scratch database (`innovative_crm_demodoc`, dropped after),
  not guessed — including the exact pending-balance figures the Assistant returns (Nisha Kulkarni ₹37,800.00,
  Divya Iyer ₹84,000.00) and the exact sidebar sections per role (`templates/base.html`): Work / Reports (hidden
  for sales) / Team / **Owner-only** (Pipelines, Business settings, **Audit history** — confirmed `@owner_required`,
  not manager). Follow-up timing is described relative ("overdue by 2 days", "due today") rather than with
  absolute dates, since `seed_demo`'s dates are computed from `now()` at seed time, not fixed.
- Scenes cover: dashboard, customer duplicate-phone gate, pipeline board, completing an overdue follow-up,
  closing a sale with a payment, the full Tour & Travel lifecycle (quote → live Confirm Booking demo → payment
  → pending balance), a cancelled booking that keeps its payment history, the business dashboard and its two CSV
  export buttons, a CSV import with the exact accepted header, the rule-based Assistant (all 6 questions, the
  "Rule-based · offline" badge, free-text keyword matching), and a role-switch tour (owner → manager → sales).
- **The offline step**: disconnect Wi-Fi/internet mid-demo and keep using the CRM (add a note, ask the
  Assistant), tying back to the phase 7 offline-install guarantee and the marketing claim on the landing page
  published earlier this session.
- `README.md`: was still "Phase 1 of 10" since phase 1 — updated to reflect all 10 phases, with a documentation
  table linking every doc (`architecture.md`, `installation.md`, `release.md`, `performance.md`, `demo.md`,
  `loadtests/README.md`) and the real management commands (`seed_demo`, `generate_load_data`, `perf_profile`,
  `purge_import_previews` were missing from the table).

### Review

No `crm-reviewer` pass: this phase added no application code, tests, or runtime behaviour — only documentation.
Every concrete claim in `docs/demo.md` was instead fact-checked directly against the running app and the real
`seed_demo` output (see above), which is the equivalent check for a docs-only phase.

### Test results

- `pytest`: **479 passed** (unchanged from phase 9 — no code touched).
- `ruff check` / `ruff format --check`: clean.

### Project status

All 10 planned phases are now implemented and committed locally. Nothing has been pushed to GitHub or tagged as
a release. Open items before a real release/1.0, carried from earlier phases:
- The 1,000-concurrent-user load target needs a run on an actual reference server (laptop results in
  `docs/performance.md` are not capacity evidence).
- The release pipeline's recommended-but-not-blocking gaps (`docs/release.md`): no dependency vulnerability
  scan, no SBOM, unsigned checksums, `v*` tags not protected by a ruleset.
- Three native-library licences inside `psycopg-binary` (MIT Kerberos, com_err, Cyrus SASL) should get one
  human legal skim per release even though their full texts are now vendored (`docs/release.md` checklist item 6).
- systemd unit hardening (phase 7) has only been checked with `systemd-analyze verify`, not a real systemd start.

---

## v1.0.0 release attempt (2026-11-26) — bug found on the real GitHub runner

User asked to tag and push a release. `pyproject.toml`/`uv.lock` bumped to 1.0.0, committed, pushed; CI green;
tagged `v1.0.0` and pushed the tag. The `Release` workflow's `test` and `build` jobs passed, but `acceptance`
failed in 10 seconds — before Docker even started.

**Cause:** `release.yml`'s `acceptance` job downloaded the `build` job's artifact to `path: release-bundle`,
which `actions/download-artifact` resolves **inside the checked-out repo** (the job's working directory).
`ops/test/run_docker_test.sh`'s very first check, `[[ -z "$(git status --porcelain)" ]]` ("Commit first —
bundles are built from HEAD"), then saw that new untracked folder and refused to run. Reproduced locally in one
command (`mkdir release-bundle && git status --porcelain` → `?? release-bundle/`). Never seen in local testing of
`CRM_BUNDLE_A` because the local tests always pointed it at a scratch directory outside the repo.

**Fix:** download to `${{ runner.temp }}/release-bundle`, outside the git workspace, in both the
`download-artifact` step and the `CRM_BUNDLE_A` env var. No app code involved; `run_docker_test.sh`'s clean-tree
check is correct to keep unconditional (it also guards the `b`/`c` test bundles, which are always built from a
fresh clone of the repo's HEAD regardless of `CRM_BUNDLE_A`).

Confirms the value of having `acceptance` actually test the artifact end-to-end on GitHub's own runner, not just
locally: this exact failure mode (artifact landing inside the workspace) could not have been caught any other
way. No release was published — `publish` is gated on `acceptance` succeeding and was correctly skipped.
Nothing public was affected (`gh release list` stayed empty throughout). The `v1.0.0` tag is being deleted and
re-pushed once the fix lands on `main`, since nothing was ever published under it.

### v1.0.0 — release draft published (2026-11-26)

Fix pushed, `v1.0.0` tag deleted and re-pushed on the fixed commit (`144100c`). Full `Release` workflow passed
end to end on GitHub's own runner: `test` (1m7s) → `build` (12s) → `acceptance` (**1m43s**, full offline Docker
install test — install, HTTPS, login, backup, restore, upgrade, failed-upgrade rollback) → `publish` (11s,
draft GitHub Release created). A draft release now exists at
https://github.com/NishantGiri581/innovative-ai-crm/releases with `innovative-ai-crm-1.0.0.tar.gz` + `SHA256SUMS`,
not yet published (draft, as designed — a person reviews and publishes it by hand).

**This closes out the project's planned work: all 10 phases implemented, reviewed, and now released as a draft
v1.0.0 on GitHub, with CI green throughout.** Open items (not blockers) carried forward: the 1,000-user load
target needs a real reference server; one human legal skim of `THIRD_PARTY_NOTICES.md`'s three link-sourced
native-library entries before the owner publishes the draft (release checklist item 6); no dependency
vulnerability scan / SBOM / signed checksums / tag protection yet (`docs/release.md`, recorded as recommendations).

**Published** (no longer a draft) at the user's instruction: https://github.com/NishantGiri581/innovative-ai-crm/releases/tag/v1.0.0

---

## Phase 11 — Integrations: outbox/inbox foundation + website enquiry form (in progress)

**Date:** 2026-11-28
**Status:** First slice implemented, tested, committed; not pushed at the time of this entry.

### Approvals

User asked for a large set of external integrations for the Tour & Travel business (website form,
WhatsApp, Facebook/Instagram Lead Ads, email, Google Calendar, Razorpay, Tally, Zoho Books, cloud
telephony, travel supplier APIs, an AI quotation-drafting assistant), with an explicit requirement
that the CRM keep working fully offline and reconcile once reconnected (durable outbox/inbox,
idempotency). This directly reverses the "no external APIs/cloud services" constraint every prior
phase was built and reviewed against. Flagged this conflict and the real accounts/approvals each
integration needs; user confirmed: "bhai online offline dono se use ho, kaam chalu karo and push
krte raho" (works both online and offline; start the work; keep pushing).

Given the size (11 integrations, several needing paid/approved provider accounts this session
cannot provision), work proceeds incrementally: build what needs no external account first (the
queue infrastructure + the website form), then add one provider at a time once its account/API
choice is made. Nothing deploys publicly or spends money without asking first (per the user's own
spec for this request).

### Completed — `apps/integrations`

- **Durable outbox** (`OutboundTask`): provider/kind/payload/status (queued → syncing → sent, or
  failed → needs_attention after `max_attempts` with exponential backoff), a caller-supplied
  `idempotency_key` (unique) so re-enqueuing the same work is a no-op, and a generic FK to the
  related CRM object. `manage.py process_outbox` claims due tasks and hands them to an adapter
  registered in `apps/integrations/adapters.py` (none implemented yet — see the table in
  `docs/release.md` for what each provider needs); unconfigured providers land as
  `needs_attention` with a clear reason rather than failing silently or looping forever.
- **Durable inbox** (`InboundEvent`): `(provider, external_event_id)` unique, so a provider's
  retried/replayed delivery is recorded and processed exactly once.
- **Website enquiry form** (`/public/enquiry/`, no login): honeypot + per-IP rate limit
  (`PublicIntakeAttempt`, mirrors the login throttle), duplicate customer reused by phone (new
  enquiry goes to their existing salesperson), new customers round-robined across the configured
  intake branch's active sales staff. Reuses `CustomerForm`/`LeadForm`/`TravelEnquiryForm` and the
  existing `create_customer`/`create_lead` services via a synthetic request for the routed staff
  member — same validation, audit trail (`Activity`, `AuditEvent`) and duplicate handling as a
  lead entered by hand, no parallel code path. Auto-schedules a first follow-up (tomorrow 11:00)
  so a website lead can't go cold unnoticed. Picks the Tour & Travel pipeline when a destination
  is given and enabled, else the business's default pipeline (verified against both).
- **Owner-only Integrations screen** (`/integrations/`): turn the website form on/off, pick its
  intake branch, outbox/inbox counts by status, recent failures with one-click retry.
- `innovative-crm-outbox.timer` (every 5 min) — the one systemd unit in this install allowed
  outbound internet (`RestrictAddressFamilies` includes AF_INET/AF_INET6; every other unit,
  including the app itself, has `IPAddressDeny=any`). Installed/enabled by `install.sh` like the
  existing maintenance timer.
- Docs: `docs/architecture.md` ("Integrations" section — design, what's implemented, what isn't
  and why), `docs/release.md` (a table of exactly what each pending integration needs from the
  owner before it can be built live), `docs/installation.md`, `.env.example`.

### Bugs found while testing (fixed before commit)

- Follow-up channel value was `"phone"` (confusing it with `Lead.Source.PHONE`); the real
  `Channel` choice is `"call"` — caught by actually running the intake end-to-end, not just unit
  tests of the pieces.
- Pipeline selection correctly fell back to the business's actual default pipeline when the Tour &
  Travel preset was inactive in this dev database (not a bug — confirmed by checking pipeline
  state directly) — temporarily reactivated it in the dev DB to also verify the travel path.
- The rate limit's threshold was read from Django settings at **module import time**
  (`RATE_LIMIT_MAX = getattr(settings, ...)` at module level), so a test overriding the setting at
  runtime had no effect and the limit silently never triggered. Fixed to read `settings.*` inside
  the function on every call, matching the proven pattern already used by the login throttle
  (`apps/accounts/throttle.py`) — found by a test that explicitly exercised the limit, not by
  reading the code.

### Test results

- `pytest`: **507 passed** (+28: website intake happy path, duplicate reuse, round robin, each
  "misconfigured" refusal, the HTTP endpoint incl. honeypot and rate limiting, outbox idempotency/
  backoff/adapter dispatch, inbox idempotency, owner-only dashboard + settings + retry).
- `ruff check` / `ruff format --check`: clean. `manage.py check`: no issues.
  `makemigrations --check --dry-run`: no changes.

### Next step

Add one provider at a time behind the same outbox/inbox, starting wherever the owner picks a
concrete provider/account first (see the table in `docs/release.md` — each needs a decision this
session cannot make alone). The Facebook/Instagram Lead Ads, Google Calendar, Razorpay, Tally/Zoho
Books, cloud telephony, travel supplier and AI-drafting pieces are all still open.

---

## Phase 11b — WhatsApp Business (Meta Cloud API)

**Date:** 2026-11-28
**Status:** Code implemented and tested (mocked network); no real send made, no webhook
registered with Meta. Committed locally; not pushed at the time of this entry.

### Approvals

User: "sab hai mere pass" (confirming they have a WhatsApp Business account) after being asked
which provider and whether they already have an account. Proceeded with the direct Meta Cloud API
(the official route, no BSP middleman) as the default interpretation; flagged this explicitly so
the user can correct it if they actually meant a BSP (360dialog/Gupshup/Twilio etc.), which would
need a different adapter.

### Completed

- `apps/integrations/providers/whatsapp.py`: outbound `send(task)` (text or approved-template
  message via the Cloud API's `/messages` endpoint, stdlib `urllib.request` only — no new
  dependency), `verify_signature` (`X-Hub-Signature-256` via `WHATSAPP_APP_SECRET`),
  `parse_webhook_payload` (flattens Meta's nested JSON into normalized message/status events).
  Raises `NotConfigured` when `WHATSAPP_ACCESS_TOKEN`/`WHATSAPP_PHONE_NUMBER_ID` are blank.
- `process_outbox` now distinguishes "no adapter registered" (generic, any future provider) from
  `NotConfigured` (adapter exists, credentials don't) — both land as `needs_attention` without
  wasting retry attempts, with a message naming exactly what to set.
- `/public/whatsapp/webhook/` (no login — Meta can't log in; the verify token and signature check
  stand in for auth): GET answers Meta's one-time subscription challenge; POST records every event
  through the existing `InboundEvent` idempotency, then matches an incoming message to a customer
  by phone and logs it on their most recently updated open enquiry as a timeline `Activity`.
  Unmatched numbers and delivery-status updates are recorded but don't touch a lead.
- `tests/test_offline_assets.py`: the offline-guarantee test that checks no application code makes
  a network call **correctly failed** the moment real network code was added — updated with an
  explicit, documented `NETWORK_ALLOWED` set (currently just this one file) plus a new test that
  keeps that list honest (fails if an allowed file stops using a network module, so nothing lingers
  there without a reason), rather than weakening or deleting the guard.
- Docs: `docs/architecture.md` ("Integrations" section expanded — what's implemented, exactly
  where the one network call is allowed and why), `docs/release.md` (WhatsApp row updated: code
  done, real credentials + an approved template + a public webhook URL still needed),
  `docs/installation.md`, `.env.example`.

### Bugs found while testing (fixed before commit)

- The incoming webhook's customer match used Meta's raw `from` number (e.g. `919988776655`, no
  `+`) directly against stored phone numbers (`+919988776655`) with no normalization — an exact
  match that could never succeed. Found by a test that actually created a matching customer and
  checked a timeline entry appeared, not by testing the parsing/signature logic in isolation. Fixed
  by running the incoming number through the existing `apps.customers.phone.normalize_phone` before
  matching — same normalizer every other phone lookup in the app already uses.
- An existing test (`test_outbox.py`) asserted the generic "no adapter configured" message using
  provider `whatsapp` — true when that test was written, false now that whatsapp has a real
  (credential-gated) adapter. Switched that test to `email` (still genuinely unregistered) and left
  a new, separate test to cover whatsapp's specific "adapter exists, not configured" path.

### Explicitly not done (needs the user's go-ahead, per their own spec's stop conditions)

- No real WhatsApp message has been sent to a real number.
- No webhook has been registered in Meta's App dashboard, and `/public/whatsapp/webhook/` is not
  reachable from the public internet (this install stays LAN-only by default) — Meta cannot
  deliver anything until a public HTTPS URL is deployed for it, a decision this session will not
  make unilaterally (see `docs/release.md` and the "Preserve the offline workflow" instruction in
  the user's original request).
- No approved message template name/variables were provided, so template sends (needed for the
  first message outside Meta's 24-hour customer-service window — e.g. a quotation) use a
  placeholder shape in code and tests; the real template name and parameter order must come from
  what is actually approved in the user's Meta Business Manager.

### Test results

- `pytest`: **523 passed** (+16 WhatsApp tests, incl. signature verification, payload parsing,
  outbound send with mocked HTTP, the full webhook HTTP path with a real signature, duplicate-event
  and unknown-number handling; 1 existing test adjusted — see bugs above). Every test mocks the
  network call; none makes a real request.
- `ruff check` / `ruff format --check`: clean. `manage.py check`: no issues.
  `makemigrations --check --dry-run`: no changes (no schema change this slice).

### Next step

Tell the user exactly what's needed to go live (template name/params, and the webhook's public
deployment decision), then move to whichever of the remaining integrations the user picks next
(Facebook/Instagram Lead Ads, email, Google Calendar, Razorpay, Tally, Zoho Books, telephony,
travel suppliers, AI drafting) — each still needs its own provider/account decision first.

---

## Phase 11c — Email + offline quotation PDF

**Date:** 2026-11-28
**Status:** Implemented and tested (locmem/test email backend); no real SMTP server used. Committed
locally; not pushed at the time of this entry.

### Approvals

User: "...email bhi send hone chahiye pura system bna do and last main hum .env main sab access dal
denge" (continuing the "build the whole thing, we'll fill in .env at the end" instruction for the
remaining 9 integrations). Tried `uv add reportlab` for PDF generation — **blocked by Claude Code's
permission system** ("Undermining Oversight": an unreviewed new dependency). Did not work around
it; built a dependency-free PDF writer instead (see below) and will ask before adding any package.

### Completed

- `apps/integrations/pdf.py`: a minimal, dependency-free PDF writer (stdlib `zlib` only) —
  Helvetica (a standard PDF font, no embedding needed), word-wrapped label/value lines, correct
  object offsets and xref table. `render_quotation_pdf(lead)` builds the content straight from a
  lead's own (and its `TravelEnquiry`'s) data — no integration or credentials needed, works fully
  offline. Verified against a real PDF renderer, not just this project's own code: `file` identifies
  it as a valid PDF 1.4 document, and macOS Quick Look (PDFKit) renders it correctly.
- `apps/integrations/providers/email.py`: Django's own SMTP backend (`django.core.mail`, already
  part of Django — no new dependency). `send(task)` delivers `{to, subject, body}` and attaches a
  freshly-rendered quotation PDF when `lead_id` is given (generated at send time, never stored as a
  stale binary in the queue). Raises `NotConfigured` without `EMAIL_HOST`/`_USER`/`_PASSWORD`.
- Lead detail page: a new "Quotation" card — **Download PDF** (works immediately, no setup) and
  **Email to <address>** (queues through the outbox) when the customer has an email on file.
  Scoped by the same `leads_for()` permission every other enquiry page uses.
- `tests/test_offline_assets.py`: extended `NETWORK_ALLOWED`/`NETWORK_MODULES` for
  `providers/email.py`; tightened the regex to match only actual import statements (it was also
  matching the `EMAIL_BACKEND` setting's string value in `config/settings/base.py`, a real false
  positive caught by running the suite, not reasoned out in advance).

### Bugs found while testing (fixed before commit)

- The quotation PDF's em dash rendered as `?` — Helvetica's WinAnsiEncoding doesn't cover the
  Unicode em-dash code point, and the writer's Latin-1 fallback silently replaced it. Fixed by
  mapping common "smart" punctuation (em/en dash, curly quotes, ellipsis) to their real
  WinAnsiEncoding bytes before falling back to replacement — caught by actually opening the
  generated file in Quick Look, not by reading the code.
- `OutboundTask.provider` is `max_length=20`; an existing test's placeholder provider name
  (`"nonexistent_provider_for_testing"`, 32 chars) overflowed it once a real DB write was attempted
  — a real schema-level bug in the test itself, not something a code read would have caught either.
  Shortened to `"no_adapter_yet"`.

### Test results

- `pytest`: **+23** (15 for `pdf.py` + `providers/email.py` together, plus the lead-detail view
  tests) on top of phase 11b's 523. Every email test uses Django's test email backend
  (`django.core.mail.outbox`); no test opens a real SMTP connection. The PDF tests decompress and
  inspect the actual content stream rather than trusting the writer's own claims.
- `ruff check` / `ruff format --check`: clean. `manage.py check`: no issues.
  `makemigrations --check --dry-run`: no changes (no schema change this slice).

### Next step

Facebook/Instagram Lead Ads (shares Meta's Graph API infrastructure with the WhatsApp work),
then Google Calendar, Razorpay, Zoho Books, Tally (offline XML export/import, per the user's own
spec's accepted alternative to a live API), cloud telephony, travel supplier APIs, and the
AI-drafting assistant (rule-based from local package data — no cloud model is approved).

---

## Phase 11d — Facebook/Instagram Lead Ads

**Date:** 2026-11-28
**Status:** Implemented and tested (mocked Graph API); no webhook registered with Meta, no real
lead fetched. Committed locally; not pushed at the time of this entry.

### Completed

- Refactored `apps.integrations.services.intake_website_enquiry` into a shared `_intake_lead(data,
  branch, *, source, followup_purpose)` core, so every "no logged-in human" intake path (website
  form, now Lead Ads) goes through the exact same customer/lead creation, duplicate handling and
  audit trail, parameterized only by where the lead came from and what the follow-up should say.
- `apps/integrations/providers/facebook_leads.py`: `fetch_lead` (Graph API `GET
  {leadgen_id}?fields=field_data,...`), `parse_lead_fields` (maps Meta's free-form `field_data`
  onto the website form's shape — known fields by name, every other question a form asks folded
  into the enquiry's message so nothing typed is silently dropped), `verify_signature`
  (`X-Hub-Signature-256`, its own `META_APP_SECRET` — usually a different Meta App from WhatsApp).
- `services.intake_facebook_lead(leadgen_id)`: fetch → map → validate through the same
  `WebsiteEnquiryForm` → `_intake_lead(..., source=Lead.Source.SOCIAL)`.
- `/public/facebook/webhook/`: same GET-challenge/POST-signed-event shape as the WhatsApp webhook;
  events recorded through `InboundEvent` (exactly-once even on Meta's retries) before being
  processed, so a transient failure fetching one lead doesn't lose track of it or reprocess others.
- `IntegrationSettings.facebook_leads_enabled` (new field, migration `0002`); reuses the existing
  `website_intake_branch`/round-robin cursor rather than adding a parallel one, since both are the
  same underlying question ("which branch handles a lead nobody at the business has seen yet").

### Bugs found while testing (fixed before commit)

- `TravelEnquiry.destination` cannot be blank, but a Facebook/Instagram lead form essentially never
  asks a "destination" question by that name — every Lead Ads submission would have failed to file
  whenever Tour & Travel was the (very likely, for this product's actual customers) default
  pipeline. Fixed: `_intake_lead` uses "Not specified yet" when the channel supplied nothing,
  exactly like a vague walk-in enquiry a human would log the same way, to be filled in on the first
  follow-up call. Found by a test using data shaped like a *real* Lead Ads form, not an idealized one.
- Separately, more significant: **the customer's email was never saved**, for the website form
  *and* every other automated intake channel — `_intake_lead`'s `CustomerForm` data never included
  an `email` key at all, so it was silently discarded regardless of source. Found via a new test
  for the Facebook path; added a direct regression test for the website form too, since the same
  bug has been live there since phase 11.

### Test results

- `pytest`: **+12** facebook_leads tests on top of phase 11c's 546 (plus the 1 new website-form
  email regression test) = **559**. Every Graph API call is mocked (`unittest.mock.patch` on
  `fetch_lead`); no test makes a real HTTP request.
- `ruff check` / `ruff format --check`: clean. `manage.py check`: no issues. One migration
  (`0002_integrationsettings_facebook_leads_enabled`), applied.

### Next step

Google Calendar, Razorpay, Zoho Books, Tally (offline XML export/import), cloud telephony, travel
supplier APIs, AI-drafting assistant.

---

## Phase 11e — Google Calendar sync

**Date:** 2026-11-28
**Status:** Implemented and tested (mocked HTTP); no real Google account connected. Committed
locally; not pushed at the time of this entry.

### Completed

- `apps/integrations/providers/google_calendar.py`: standard OAuth2 refresh-token grant (no web
  consent flow in this project — the refresh token is obtained once, manually, outside the CRM;
  see docs/installation.md), then create/update/delete against Calendar API v3. Event times carry
  `settings.TIME_ZONE` explicitly (`CRM_TIME_ZONE`, default `Asia/Kolkata`) rather than relying on
  an implicit UTC interpretation, per the spec's explicit call to verify the time-zone mapping.
- `services.enqueue_calendar_sync`/`enqueue_calendar_delete`: looks up the Google event id from the
  **last successfully sent** sync of the same CRM object so an edit PATCHes it instead of creating
  a duplicate, and a cancellation deletes the right one. Idempotency keyed on a caller-supplied
  `version` (defaults to the object's own `updated_at` where it has one).
- `apps/integrations/signals.py`: a `post_save` receiver on `FollowUp`, connected from
  `IntegrationsConfig.ready()` — `apps.followups` has no import of or reference to
  `apps.integrations` at all; the signal is the only coupling, and does nothing unless
  `IntegrationSettings.google_calendar_enabled` is on. A pending follow-up is synced (created or
  rescheduled); a follow-up that becomes done/cancelled has its event queued for deletion.
- `IntegrationSettings.google_calendar_enabled` (migration `0003`), shown on the Integrations
  settings form like the other two toggles.

### Bugs found while testing (fixed before commit)

- `enqueue_calendar_sync` assumed every synced model has an `updated_at` field (true for `Lead`,
  used to build its idempotency key) — `FollowUp` has no such field (`created_at`, `due_at`,
  `completed_at`, but nothing that bumps on every save). Every real follow-up would have crashed
  the save that creates it. Fixed by accepting an explicit `version=` from the caller, with
  `updated_at` only as the default when a model actually has one; the signal passes the follow-up's
  own `due_at` (a reschedule is exactly the case that should re-sync; status changes are handled
  separately by the same receiver). Found by a test that actually created a `FollowUp` the normal
  way, not by exercising the calendar code against a hand-built object.

### Test results

- `pytest`: **+11** on top of phase 11d's 559 = **570**. Covers adapter create/update/delete,
  "delete with nothing to delete" as a no-op, idempotent re-enqueue of an unchanged object, event-id
  reuse across an edit, `process_outbox` end to end, and the follow-up signal both enqueuing a sync
  and queuing a deletion — with the integration off, nothing is queued at all. Every Google API call
  is mocked; no test makes a real request or reads a real refresh token.
- `ruff check` / `ruff format --check`: clean. `manage.py check`: no issues. One migration
  (`0003_integrationsettings_google_calendar_enabled`), applied.

### Next step

Razorpay, Zoho Books, Tally (offline XML export/import), cloud telephony, travel supplier APIs,
the AI-drafting assistant.

---

## Phase 12 — Product scope narrowed: Tour & Travel only

**Date:** 2026-11-30
**Status:** Complete, committed and pushed to `origin/main` (commit `aecab27`).

### Approvals received (user, 2026-11-30)

Owner decided to stop building for showroom/coaching/agency businesses and make this CRM
Tour & Travel–only, permanently (database, backend and frontend). Confirmed via `/plan` mode
before implementation; confirmed the local dev DB and this pre-release repo had no real
customer data to protect, so destructive data deletion was approved.

### Completed

- `apps/organizations/models.py`: `Business.Vertical` trimmed to `TRAVEL` only (was
  SHOWROOM/COACHING/AGENCY/TRAVEL), default `TRAVEL`.
- `apps/leads/models.py`: `Pipeline.Preset` trimmed to `TRAVEL` + `CUSTOM` (was
  SHOWROOM/COACHING/AGENCY/TRAVEL/CUSTOM). Owners can still build their own custom pipeline.
- `apps/leads/presets.py`: `PRESETS` dict now has only the `"travel"` entry.
- New migrations, both already applied to the local dev DB:
  - `apps/organizations/migrations/0003_travel_only_vertical.py` — folds any non-travel
    `Business.vertical` into `travel`, then shrinks the field's `choices`.
  - `apps/leads/migrations/0006_travel_only_presets.py` — **permanently deletes** any pipeline
    (and its leads, deals, payments, follow-ups, activities, import batches) created under the
    showroom/coaching/agency presets, in FK-safe order, then shrinks `Pipeline.Preset`'s
    `choices`. Ran for real against the local dev DB, which did have data under all three old
    presets — verified clean afterward (`Pipeline.objects.values_list("preset")` → `["travel"]`).
  - `apps/followups/migrations/0002_alter_followup_channel.py` — cosmetic: `Channel.VISIT` label
    "Showroom / office visit" → "Office visit" (the stored value `"visit"` is unchanged).
- `apps/accounts/management/commands/setup_business.py`: `--vertical` default now `"travel"`.
- `apps/leads/management/commands/seed_demo.py`: removed the whole "showroom: 16 enquiries"
  demo block; now seeds only the Tour & Travel scenario (10 customers/leads, 4 bookings, 1
  cancelled). Demo business renamed `"Demo Mobiles & Holidays"` → `"Demo Holidays"`.
- `conftest.py`: `business` fixture now creates a `TRAVEL`-vertical `Business`; the old
  `showroom` fixture (which called `enable_preset("showroom")`) was replaced with `other_pipeline`
  — a directly-constructed `CUSTOM`-preset pipeline with the same 6 stage keys/names the old
  showroom preset had (`new`/`demo`/`negotiation`/`follow_up`/`won`/`lost`), so the many tests
  that use "a second, non-travel pipeline" to prove travel-only code paths don't break ordinary
  ones keep working unchanged in spirit. Renamed at every call site across
  `apps/{assistant,sales,followups,leads,imports,integrations,travel,reports}/tests/*.py`
  (fixture name, dict keys, a couple of test names and one assertion semantics change in
  `test_website_enquiry.py` — "falls back to the showroom pipeline" is now "falls back to the
  default pipeline").
- Docs updated to match: `README.md` (one-line description), `docs/architecture.md` (pipelines
  section), `docs/installation.md` (`setup_business` example), `docs/demo.md` (full rewrite of
  the showroom-specific demo scenes into Tour & Travel-only scenes, with customer
  names/stages/amounts re-captured from an actual `seed_demo` run so the script stays accurate).
- `apps/accounts/permissions.py`: docstring example "small showroom" → "small travel agency".

### Test results

- `pytest`: **583 passed** (full suite, after the fixture rename and `seed_demo` count/assertion
  updates — e.g. `Customer.objects.count()` 26→10, `Deal.objects.filter(status="active").count()`
  ≥4→≥3, pending `FollowUp` count ≥10→≥4, all re-derived from a real `seed_demo` run rather than
  guessed).
- `ruff check` / `ruff format --check`: clean. `manage.py check`: no issues.
  `makemigrations --check --dry-run`: no changes detected (model state matches migrations exactly).
- Migration dry run for real: applied all three new migrations to the local dev DB
  (`innovative_crm_dev`), which had live data under showroom/coaching/agency pipelines; confirmed
  afterward that only the `travel` pipeline remains and `Business.current().vertical == "travel"`.

### Also done this session (not part of this phase's commit)

- Reset the password for the owner account `nishantgiri581@gmail.com` on the local dev DB via
  `manage.py reset_owner_password` (new password told to the user directly in chat, never written
  to a file or to this journal).
- Started `manage.py runserver 127.0.0.1:8000` for local use — dev-only, not a production
  deployment.

### Next step

- **Razorpay integration is mid-flight and uncommitted** (`apps/integrations/{adapters.py,
  providers/razorpay.py, razorpay_urls.py}`, `apps/integrations/tests/test_razorpay.py`, plus
  edits to `models.py`, `services.py`, `views.py`, `process_outbox.py`, `config/settings/base.py`,
  `config/urls.py`, `tests/test_offline_assets.py`). It predates this phase, was deliberately left
  untouched and unstaged throughout this phase's commit, and has **not** been tested or reviewed
  — pick it up, test it, and commit it as its own phase entry before touching it further.
- No real Ubuntu server is available yet for an actual on-premise install
  (`docs/installation.md`). The release-bundle step (`ops/scripts/build_release.sh`) also needs a
  clean working tree, which is currently blocked by the uncommitted Razorpay work above.
- Zoho Books, Tally, cloud telephony, travel supplier APIs, the AI-drafting assistant — unchanged
  from phase 11e's list.

> The "Next step" above records the state at the end of Phase 12. Phase 13 below supersedes it.

---

## Phase 13 — Data-safe legacy pipelines and Razorpay hardening (implemented, pushed)

### Approved scope

The user approved one phase at a time: make the Phase 12 pipeline migration data-safe and harden
the existing Razorpay work using mocked provider calls only. No live credentials, real provider
verification, public deployment or real-data deletion is authorized.

### Changes made

- Changed `apps/leads/migrations/0006_travel_only_presets.py` to remove its destructive deletion
  operation while retaining the travel/custom choices.
- Added reversible migration `0007_archive_legacy_pipelines.py` and nullable legacy metadata fields.
  It converts showroom/coaching/agency pipelines to inactive custom pipelines and retains their
  leads, stages and related records. It preserves the former active/default state and moves an
  archived default to an active travel pipeline when one exists. The reverse operation restores the
  original preset and active/default state.
- Important data limitation: Phase 12's old `0006` was already applied to the local development
  database and deleted its legacy records. Editing an already-applied migration does not restore
  that data; it is unrecoverable from the current database unless a separate backup exists. The new
  migration protects installations where that old destructive migration has not yet run.
- Completed the existing Razorpay implementation around queued payment links and signed webhook
  reconciliation. Payment link creation requires an explicit default-off `RAZORPAY_ENABLED` flag
  and all three `RAZORPAY_*` credentials. Outstanding link amounts reserve balance under the deal
  lock; an owner must confirm provider-side cancellation/expiry before releasing a reservation.
  Uncertain provider creates are not retried automatically, and retries require explicit owner
  confirmation. Verified webhook values must match the sent link, currency, status and exact amount.
  Mismatches stay visible for owner reconciliation. Provider response bodies are excluded from
  stored errors to avoid leaking customer data.
- Added focused tests for migration preservation/reversal, payment amounts, status/currency
  mismatches, duplicate/replayed events, missing configuration, permissions and sensitive provider
  error output. All Razorpay network calls in tests are mocked.
- Updated README, architecture, release, installation and environment example documentation.

### Verification status

Phase 13 is in pushed commit `c11150f`. The current full project suite passes, including migration,
Razorpay and reconciliation coverage; calls are mocked. Ruff, Django checks and migration
consistency pass. No live Razorpay call, sandbox verification, public webhook reachability check or
production acceptance has occurred. No migration was applied to the local business database during
Phase 13. The earlier Phase 12 application of the destructive migration is the exception noted above.

### Remaining gates

The migration cannot restore records deleted by the already-applied Phase 12 migration. Any recovery
requires a separate verified backup. Razorpay remains unverified against a live provider.

---

## Phase 14 — Travel catalog foundation (implemented, pushed)

### Approved scope

Started after explicit push approval for Phase 13. This slice implements destination and
manually maintained travel-package masters only. It does not implement fixed departures,
supplier availability, live supplier APIs or booking confirmation.

### TDD status

- Added focused catalog tests before models/forms/views existed.
- Destination and package case-insensitive codes are unique in the model/DB and mapped to field
  validation errors in the UI.
- Catalog writes are owner-only; owner/manager may view active catalog lists.
- Travel enquiries can select an active package, and existing inactive packages remain selectable
  for an already-linked enquiry.
- Package prices render with the package currency instead of assuming INR.
- Concurrent duplicate creates are converted to form validation errors instead of HTTP 500.
- 60 Phase 14 travel/catalog tests pass in the combined travel run.
- Ruff lint/format, Django check and migration consistency pass.

### Not complete

Phase 14 delivered only the catalog slice. Fixed departures, itineraries, quotations and supplier
costing were added in subsequent pushed or active phases. Manual reservation confirmation, vouchers,
refunds and completion workflows remain open.

---

## Phase 15 — Fixed departures and group tours (implemented, pushed)

### Scope

Fixed-departure schedules and one manually managed group tour per departure. The implementation
does not call a GDS, hotel, airline or supplier API and does not claim live availability.

### Completed

- Added `FixedDeparture` and `GroupTour` models with unique codes/references, date/seat/price
  constraints and one-to-one tour/departure linkage.
- Added owner-only create/confirm/complete actions and owner/manager read access.
- Closed/cancelled departures show zero remaining seats.
- Group-tour confirmation requires an open departure; completion requires the departure to end.
- Added paginated/selected-relation departure listing and audit events.
- Added 71 travel/fixed-departure/catalog tests in the combined travel run.
- Ruff lint/format, Django check and migration consistency pass.

### Not complete

Still open: manual reservation records, hotel/flight/transport/sightseeing bookings, vouchers, visas,
insurance, documents, refund/settlement workflows and later phases.

---

## Phase 16 — Versioned itinerary builder (implemented, pushed)

### Scope

Day-wise itinerary drafts with revision history, customer-sharing status and owner finalization.
No AI-generated itinerary, external message or supplier integration is included.

### Completed

- Added `ItineraryRevision` and `ItineraryDay` models with revision/day uniqueness and minimum
  version/day constraints.
- Added draft, shared and final lifecycle states.
- Shared/final revisions and shared/final day rows are protected from direct editing.
- Added latest-version copy behavior for a new revision.
- Added trip-date bounds and lead-edit revalidation against existing itinerary days.
- Added owner-only finalization and scope-safe share/day/create actions.
- Added audit events and lead-detail itinerary UI.
- Added cross-scope, immutability and lifecycle tests.
- Ruff lint/format, Django check and migration consistency pass.

### Not complete

Manual reservations and the later finance, integration, marketing, AI and public-gateway phases
remain open.

---

## Phase 17 — Quotation versioning and customer approval (implemented, pushed)

### Scope

Versioned draft/share/accepted/rejected/expired quotations linked to the existing travel model.
Quotation email is queued only for an explicitly selected shared/accepted version through the
existing outbox; tests use Django's in-memory email backend and no real message was sent.
No live payment or paid accounting API is included.

### Completed

- Added `Quotation` revisions with lead/version uniqueness and decimal constraints.
- Enforced subtotal, discount, tax and grand-total formula invariants in the form and database.
- Added scoped draft creation, revision copy, sharing, customer approval, rejection and expiry.
- Added draft editing and database guards for immutable shared/terminal versions and identity.
- Added owner/manager approval and expiry policies.
- Fresh validity dates are required for new revisions.
- Shared/terminal quotations are protected from model saves and bulk database updates.
- PDF and email actions select a specific version; draft or expired quotations cannot be emailed.
- Added lead-detail version display and lifecycle actions.
- Full suite: 680 tests pass. Ruff, formatting, Django check and migration consistency pass.
- Email/PDF tests are mocked; SMTP connectivity, real delivery and production rollout are not verified.

### Not complete

Manual reservation records, hotel/flight/transport/sightseeing bookings, vouchers, visa/insurance/
document records, refunds/vendor settlements and later finance/integration/marketing/AI/gateway
phases remain open.

---

## Phase 18 — Supplier directory, quotation costs and markup (implemented, not pushed)

### Scope

Manually maintained travel-supplier records and supplier cost lines attached to quotation drafts.
Cost-plus markup is applied to the sum of supplier costs in the quotation currency. No FX rate,
supplier availability, reservation, or supplier API is fetched or inferred.

### Completed

- Added owner-managed supplier records with active/inactive lifecycle and manager/owner directory access.
- Added supplier cost lines with positive unit cost/quantity that use the quotation's currency;
  no separate currency conversion is implied.
- Added cost-plus markup calculation with cent rounding, discount/tax separation and decimal-range guards.
- Cost changes invalidate applied costing; quotes with cost lines cannot be shared until costing is applied.
- New revisions copy supplier cost lines and recalculate applied snapshots; costed revisions cannot
  change currency without an explicitly supported conversion workflow.
- Added PostgreSQL guards for cost-line lifecycle, applied-cost totals and shared quotation immutability.
- Added audit events and branch-scoped costing actions.
- Full suite: 693 tests pass. Ruff, formatting, Django check and migration consistency pass.
- Read-only CRM review found no issues in the Phase 18 slice.
- Tests use the PostgreSQL test database; no migration was applied to the local business database and
  no supplier booking/availability or external provider behavior was verified.

### Not complete

Manual reservation records, hotel/flight/transport/sightseeing bookings, vouchers, visa/insurance/
document records, cancellation/refund/vendor settlement workflows, and later finance, integration,
marketing, AI and gateway phases remain open.

---

## Phase 19 — Manual hotel reservation records

**Date:** 2026-12-01
**Status:** Implemented locally and published on the Phase 19 branch. No hotel API or paid
service added or contacted.

### Completed

- Added `HotelReservation`, linked to the protected `TravelBooking` (and therefore its travel
  enquiry/itinerary), with hotel/vendor, location, room category, rooms, occupants, check-in/out,
  meals, reference number, creator and timestamps.
- Statuses: requested, pending, confirmed, cancelled and completed. New records default to
  requested; cancelled and completed records are terminal, read-only history. Other status moves
  cannot regress.
- Confirmation basis is always visible: **Agency recorded — not supplier verified** or **Supplier
  confirmed — recorded manually**. Supplier confirmation is never inferred: staff must choose it,
  use an eligible status and supply the hotel's/supplier's real reference. Form and database checks
  back this rule. Every form and itinerary view also states that the CRM does not check availability
  or contact a supplier.
- Validation: check-out after check-in; stay contained within booking dates; rooms/occupants 1–999;
  rooms no greater than occupants; occupants no greater than the booking's travellers. Intrinsic
  rules are database constraints; booking-relative rules are server-side because SQL check
  constraints cannot reference another table.
- Permissions reuse the lead scope: owner all, manager in assigned branches, sales only when the
  booking is assigned to them. Out-of-scope add/edit URLs return 404.
- Create/update actions and their audit rows commit atomically as
  `travel.hotel_reservation_created` / `travel.hotel_reservation_updated`; status changes retain
  old/new values. There is no delete endpoint.
- Booking detail now has a Hotel itinerary table and add/edit flow. Multiple stays can be recorded
  for one itinerary, including cancelled history.
- Migration: `travel/0004_hotelreservation.py`. Documentation updated in
  `docs/architecture.md`.

### Test results

- TDD: wrote the Phase 19 tests first and captured the expected missing-model failure. The first
  implemented PostgreSQL run found a raw-date audit serialization bug; fixed by reusing the audit
  service's existing JSON-safe change serializer.
- Focused Phase 19 tests: **18 passed**. All travel tests: **70 passed** (the full-suite run
  includes both totals).
- `ruff check .`, `ruff format --check .`, `manage.py check` and
  `makemigrations --check --dry-run`: clean.
- Full suite: **579 passed, 2 failed**. Both failures are pre-existing Windows portability issues,
  outside Phase 19 and unchanged here: `test_application_code_makes_no_network_calls` compares its
  forward-slash allowlist to Windows backslash paths; `test_seed_demo_loads_consistent_data`
  requires POSIX mode `0600` on Windows and expects `demo.manager`, although the current seeder
  writes branch-specific manager usernames. All Phase 19 tests passed. Tests used a separate
  temporary PostgreSQL 17 cluster because this checkout has no local `.env`; no existing database
  or credentials were changed.

### Explicitly not done

- No live hotel/supplier API, availability lookup, supplier communication or paid service.
- No record is automatically marked confirmed and no supplier confirmation is fabricated.

---

## Phase 20 — Manual flight, transport and sightseeing records

**Date:** 2026-12-03
**Status:** Implemented locally. Commit and push pending separate approval.

- Travel enquiries list flight sectors with airline, route, departure/arrival, passengers and an
  optional PNR or reference. Transport covers pickup, drop-off and intercity trips with a vendor
  and optional driver. Sightseeing links an activity to its enquiry's itinerary day and a package.
- Statuses are draft, requested, confirmed, cancelled and completed. Staff can record a vendor
  confirmation received independently, using its actual reference. Live availability remains
  unverified and all records work offline.
- Enquiry scope controls read and write access. Edits lock the enquiry and reject stale versions.
  Cancellation requires a reason and keeps the service details as read-only history. Audit tracks
  changes without copying PNR or reference values.
- TDD covered owner, manager and sales scope, out-of-scope edits, stale saves, cancellation history,
  flight validation, transport types and sightseeing links. Migration
  `travel/0010_manualtravelservice.py` applied successfully to an isolated PostgreSQL database.
- Final travel suite: **134 passed**, including **15 Phase 20 tests**. Ruff lint/format, Django
  system checks and migration drift checks passed. The broader Windows run returned **724 passed,
  2 failed** on the same demo credential file-mode and network allowlist path-separator checks
  recorded in Phase 19.

---

## Phase 21 — Visa, insurance and customer document tracking

**Date:** 2026-12-03
**Status:** Implemented locally. Commit and push require approval.

- Customer travel tracking records visa applications, insurance policies and document references
  or attachments. The scoped reminder queue shows appointments due within seven days and
  expiries within 30 days, including overdue items.
- Owners and in-scope managers record affirmative consent. Document operations require consent,
  customer scope and role or permission. Passport and policy numbers, document references and
  uploaded bytes are encrypted before database writes. The deployment administrator supplies the
  key separately. No external visa, insurer or document service is used.
- Tests cover date boundaries, upload size and type, CSRF, missing keys, branch and document
  permissions, consent withdrawal, stale updates, audit and customer merge protection.
- The Phase 21 migration applied on a disposable PostgreSQL instance. Django system checks,
  migration consistency, Ruff and the dependency audit passed. The full Windows run reported
  739 passes and the same two existing failures recorded in Phase 19. The final travel and
  customer suite passed all 222 tests. The production deployment check reported the existing
  HSTS policy warning.

---

## Phase 22 — Vendor master and travel vouchers

**Date:** 2026-12-03

- The vendor master extends the shared supplier directory with GSTIN, contract dates and
  references, a protected-archive document ID, and settlement details. Owners maintain the
  directory, managers can view it, and reservation staff can select matching vendor names.
- Confirmed manual hotel, flight, transport and sightseeing reservations can issue printable
  vouchers. Each version freezes the customer-facing itinerary, traveller, booking, supplier
  and cancellation details with the PDF bytes. PostgreSQL blocks updates and deletes to issued
  versions. Agency-recorded status stays distinct from supplier confirmation received manually.
- All 11 Phase 22 tests passed. They cover role and branch scope, reservation state, concurrent
  issuance, version history, PDF content and pagination. Visual review checked multipage Latin
  and Devanagari examples. The pagination test found a footer-only trailing page, which was fixed.
- Ruff, Django checks, the dependency audit and migration checks passed. Migration
  `travel/0012_vendor_master_and_vouchers` was applied, reversed and reapplied on disposable
  PostgreSQL. The deployment check reported the existing HSTS policy warning. The full Windows
  run passed 752 tests and hit the same two failures recorded in Phase 21.

---

## Phase 23 — Travel cancellation, refund recording and trip completion

**Date:** 2026-12-03

- The enquiry, deal, booking and outstanding reservations share one cancellation transaction.
  Cancelled vouchers remain immutable and download as historical copies. An open enquiry closes
  as lost, while booked enquiries retain their historical won status.
- The cancellation captures the reason, supplier penalty and assessed refund eligibility.
  Owners review refund requests. After approval, an owner or manager can record a payout
  completed outside the CRM. Refund references and state checks prevent duplicate payouts.
- Original payments remain in place. Reports separate gross receipts, paid refunds, net receipts
  and approved refunds due. Cancelled balances are zero; completed trips can still have
  collectible balances. Completion requires the confirmed trip and reservations to have ended.
- Phase 23 tests cover permissions, replay and concurrency, rollback, payment void guards,
  voucher archive status and completion dates. Migration `travel/0013_cancellation_and_refunds`
  applied on a fresh database and backfilled a synthetic legacy cancellation while preserving
  the original payment and unknown fields.
- The final travel, sales and reports suite passed 236 tests. The full Windows run passed
  762 tests and hit the same two existing failures recorded in Phase 22. Ruff, the Django
  system check, dependency audit and migration consistency checks passed. The deployment
  check reported the existing HSTS policy warning.

---

## Phase 24 — Installment invoices, GST and local payment reconciliation

**Date:** 2026-12-03

- Owners configure billing and the domestic GST profile in Business settings. An owner or
  in-scope manager can issue a printable INR invoice from an accepted quotation or booking.
  GST, booking totals and installment schedules must match exactly to paise.
- Each issued invoice freezes its billing details and numbered installment schedule. Its
  number comes from the financial-year series. PostgreSQL protects issued ledger rows.
  Invoice status reflects due dates, valid applications and trip cancellation.
- Reconciliation applies existing receipts in full across installments. Replays retain the
  original allocation. Razorpay receipts require matching processed capture and paid-link
  records in the local ledger. Voiding a receipt reopens the balance and keeps its history.
- The final Phase 24 suite passed all 14 tests, including concurrent numbering and receipt
  application, permission checks and an offline Razorpay inbox-to-invoice test. The broader
  billing, sales and Razorpay run passed 127 tests. The full Windows run passed 775 tests and
  reported the same two failures recorded in Phase 23.
- Ruff, Django checks, dependency audit and migration consistency passed. Both migrations
  applied on disposable PostgreSQL; the upgrade probe preserved a pre-Phase 24 business and
  left its GST profile unconfigured. The deployment check reported the existing HSTS warning.

---

## Phase 26 — Offline Tally and Zoho Books accounting exports

**Date:** 2026-12-04

- Both providers are opt-in and owner-managed. Issued INR invoice exports use stable outbox
  identities and freeze the destination, party, account and tax mappings.
- The approved Tally workflow prepares one Sales voucher XML and compares a saved Tally
  voucher against the original invoice. It refuses mismatches and flags a second master ID
  while retaining the original evidence. The CRM stores the digest and ID.
- Zoho Books India uses OAuth credentials from the service environment. The worker verifies
  mappings and exact amounts and creates at most one draft per task. After an uncertain
  write, retries are lookup-only. Provider response bodies and credentials stay out of logs.
- Tests use synthetic Tally XML and mocked Zoho responses. Real TallyPrime and Zoho Books
  acceptance remain unverified. The final accounting, outbox and offline checks passed
  25 tests. The Windows offline allowlist test now normalizes paths.
- Ruff, Django checks and dependency audit passed. Migration `integrations/0006_accounting_exports`
  applied, reversed and reapplied on disposable PostgreSQL. The full Windows run passed 787
  tests and reported the existing demo-seed failure. The deployment check reported the
  existing HSTS warning.

---

## Phase 25 — Credit notes, refund reconciliation and vendor finance

**Date:** 2026-12-04

- Owners issue numbered credit notes against cancelled invoices with the original GST split.
  Voids preserve the document and may not remove credit supporting an approved or paid refund.
- Cancellation refunds preserve request, owner decision and actual payout. An owner can match
  a paid refund against statement evidence. The local journal uses unique payout and statement
  references to prevent duplicate entries.
- Vendor bills, advances, payments, allocations and expenses use the trip journal. The
  invoice-based profit/loss view excludes cash movements from expenses and shows remaining
  vendor balances. Corrections append journal reversals.
- The final travel, sales, reports and accounting regression run passed 269 tests. Lint,
  Django checks, dependency audit and migration consistency passed. Migration
  `travel/0015_trip_finance_journal` applied on a fresh database and carried a synthetic
  legacy payout forward without inferring reconciliation. The deployment check reported
  the existing HSTS warning. The full Windows suite passed 797 tests and reported the
  existing demo-seed test failure.

## Phase 30 — Local integration hardening

**Date:** 2026-12-04

- Phase 29 was accepted before local work started. Public HTTPS gateway work requires its
  own deployment approval. The existing offline CRM and private PostgreSQL architecture apply.
- Signed intake gained bounded request sizes and database-backed throttling. The reversible
  queue migration encrypts bodies and provider results and preserves Razorpay capture lookup.
  The worker orders pending tasks per linked record and provider, applies bounded retries,
  holds uncertain sends for review, and records operational checkpoints.
- Owners can record provider evidence without resending. The storage command authenticates
  ciphertext for queues and existing travel and communication documents. Optional Ollama
  drafts use scoped aggregate data, with human review and no model-triggered actions.
- CI scans locked dependencies and exports a CycloneDX SBOM. The local migration upgrade,
  rollback and reapply preserved synthetic Phase 29 queue evidence. The dependency audit and
  storage regression checks passed. The full suite passed 840 tests. The deployment check
  reported the existing HSTS warning.
- The standard staff k6 scenario passed at 10 virtual users on a single isolated Docker host
  using 1,200 synthetic customers. The run had 0 request failures out of 148, 130 passing checks
  and 8 successful writes. The reference-server 1,000-user acceptance run remains open.

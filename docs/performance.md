# Performance — Innovative Ai CRM

The 1,000+ concurrent user target is an **acceptance test on a documented reference server**
(phase 8). Nothing in this file claims that target yet. Results from the development laptop are
query-plan evidence only, not capacity evidence.

## Query profiling log

### 2026-11-25 — Phase 2: customer list and search

**Environment:** Apple M1, 8 GB RAM, macOS 27.2, PostgreSQL 15 (Homebrew, default config),
Django 5.2.19. Dev laptop, not a reference server.

**Method:** 50,000 synthetic customers, 10 branches, 100 sales staff, inserted inside a
transaction in the dev database, `ANALYZE`, then `QuerySet.explain(analyze=True)` for each
query, then rolled back (dev data unchanged). Script kept outside the repo; it will be turned
into a repeatable `loadtests/` fixture generator in phase 8.

| Query (page of 25, newest first) | Before | After | Plan after |
|---|---|---|---|
| Manager list (branch scope) | 5.2 ms | 6.4 ms | index (`customer_branch_recent_idx`) |
| Sales list (assignee scope) | 0.08 ms | 0.12 ms | index `customer_assignee_recent_idx` |
| Exact phone lookup | 8.77 ms, **seq scan** | 0.024 ms | btree `customer_phone_idx` + partial `customer_alt_phone_idx` |
| Partial phone (5 digits) | 7.31 ms, **seq scan** | 2.25 ms | GIN trigram `customer_phone_trgm` + `customer_alt_phone_trgm` |
| Name search | 19.1 ms, **seq scan** | 1.47 ms | GIN trigram `customer_name_trgm` on `UPPER(name)` |

**Cause of the seq scans:** (1) a full phone number was searched with `LIKE '%…%'` instead of
equality; (2) `alt_phone` had no trigram index; (3) the text search OR-ed name with
`email`/`city` equality, which had no matching indexes, so the planner could not combine
index scans.

**Fix:** `apps/customers/selectors.py::search_customers` picks one indexed strategy per
query shape: full number → equality; 4+ digits → trigram `LIKE`; contains `@` → email btree
(partial index, emails stored lower-case); otherwise → name trigram `ILIKE`.

Other measures already in place: pagination (25/page) on every list, `select_related` for
branch/assignee (list page query count is bounded by a test), and scoping filters that match
the composite indexes `(branch, -updated_at)` and `(assigned_to, -updated_at)`.

### 2026-11-25 — Phase 3: enquiries, board, owner lists (and review fixes)

Same laptop and method: 50,000 customers + 50,000 Tour & Travel enquiries (with travel details),
10 branches, 100 sales staff, rolled back afterwards.

| Query | Before | After | Change |
|---|---|---|---|
| Owner customer list (newest 25) | 9.58 ms, seq scans | 0.21 ms | owners skip scope subqueries; new `customer_recent_idx (-updated_at, -id)` |
| Sales customer list (own + via enquiries) | 1.44 ms | 1.93 ms | index scans (two OR-ed subqueries) |
| Owner open enquiries (newest 25) | 0.30 ms | 0.36 ms | `lead_status_recent_idx (status, -updated_at, -id)` |
| Manager open enquiries | 1.63 ms | 1.39 ms | `lead_branch_status_idx` |
| Sales open enquiries | 0.23 ms | 0.30 ms | `lead_assignee_status_idx` |
| Enquiry search by phone digits | 183.7 ms | 4.35 ms | resolve customers via trigram phone index first |
| Board stage counts (manager) | 1.58 ms | 1.77 ms | — |
| Board cards for one stage (manager) | 150.3 ms | 6.07 ms | order by `-updated_at` to use `lead_stage_recent_idx` |

Remaining sequential scans are on tiny tables (users, branches). Page-level query counts are
bounded by tests: customer list ≤ 12 per role, enquiry list/board ≤ 20, enquiry detail ≤ 25.

### 2026-11-25 — Phase 4: follow-ups

50,000 enquiries with one pending follow-up each (due ±20 days) plus 50,000 completed ones, same laptop,
rolled back. `EXPLAIN ANALYZE` execution times for a page of 25; counts are wall time for the single
aggregate (4 buckets):

| Query | Owner | Manager (1 of 10 branches) | Sales (1 of 100) |
|---|---|---|---|
| Bucket counts | 15.7 ms (was 20.0 before narrowing the base filter) | 5.4 ms | 4.3 ms |
| Due today list | 0.88 ms | 11.2 ms | 0.26 ms |
| Overdue list | 0.99 ms | 2.7 ms | 0.32 ms |

The owner count is dominated by genuinely overdue rows (~20 days of backlog in the synthetic data).
Query counts bounded by tests: dashboard and follow-up list ≤ 15 queries.

### 2026-11-26 — Phase 6: dashboard, travel views, assistant

50,000 travel enquiries (10,000 won with deal + booking + payment), same laptop, rolled back.
Wall time per call (warm):

| Call | Owner | Manager (1/10 branches) | Sales (1/100) |
|---|---|---|---|
| Dashboard summary | 58–96 ms | 27–31 ms | 10–14 ms |
| By-staff table | 39 ms | 28 ms | 4 ms |
| Travel views (10 queries) | **632 → 457 ms** | **1,299 → 168 ms** | 30 → 36 ms |
| Assistant: pending balances | 61–65 ms | 47–49 ms | 6–22 ms |
| Assistant: departures this week | 5 ms | 10 ms | 9 ms |

Cause of the slow travel views: the pending-balance list scoped deals through a *nested* subquery
(bookings → deals → enquiry scope), so PostgreSQL re-evaluated the balance subquery per row (1.17 s
for one query). Fix: scope by join conditions on the enquiry (`record_scope_q`, same rule as
`scope_records`) and aggregate counts/totals together. Remaining owner time is dominated by the
"new this week" / "quotes" lists, inflated here because every synthetic enquiry was created "now";
real data has far fewer rows in a 7-day window. To be re-measured with representative data in phase 8.

### 2026-11-26 — Phase 6 review: CSV import at 2,000 rows (travel pipeline)

| Step | Before | After |
|---|---|---|
| Upload + preview (validate 2,000 rows) | 5,146 ms, 8,995 queries | 496 ms, 5 queries |
| Confirm (2,000 customers + enquiries + travel details + follow-ups + timeline) | 5,683 ms | 1,106 ms, 19 queries |

Causes: per-row lookups (staff branches, phone matches, scope checks) and Django ModelForm validation running one
query per check constraint per row. Fix: batch all lookups before the loop, skip ModelForm model-validation for
import rows (the database enforces the same constraints on insert), and bulk-insert at confirm.

### 2026-11-26 — Phase 8: representative data, every main page per role

**Data:** `manage.py generate_load_data` (repeatable, seed 2026): 10 branches, 111 staff, 50,000 customers,
57,527 travel enquiries over 24 months (older mostly closed, recent mostly open), 100,728 follow-ups (one pending
per open enquiry, a week of overdue backlog), 11,466 deals + bookings, 20,884 payments, 208,424 timeline entries.
Generated in 76 s. **Method:** `manage.py perf_profile` — each page rendered in-process (Django test client, no
network/Gunicorn) as each role, median of 7 warm runs. Same M1 laptop, PostgreSQL 15 (Homebrew, default config).

| Page | Owner ms (queries) | Manager ms (queries) | Sales ms (queries) |
|---|---|---|---|
| Home dashboard | 38 (7) | 44 (8) | 22 (7) |
| Customers list | 17 (7) | 27 (7) | 18 (6) |
| Customer search: name / phone digits | 14 / 25 (7) | 23 / 22 (7/6) | 26 / 15 (6/5) |
| Enquiries (open) / search "Goa" | 24 / 43 (8) | 25 / 79 (8) | 14 / 13 (7) |
| Pipeline board | 27 (11) | 27 (11) | 18 (11) |
| Follow-ups due today / overdue | 34 / 33 (8) | 31 / 48 (8) | 17 / 21 (7) |
| Business dashboard incl. travel views | **236 (33)** | 117 (33) | — (no access) |
| Assistant: departures / pending balances | 6 / 16 (5) | 9 / 15 (5) | 10 / 16 (5) |
| Travel enquiry with booking + payments | 25 (12) | 26 (12) | 19 (9) |
| Customer profile | 23 (12) | 26 (12) | 17 (11) |

Findings:
- With history spread over 24 months the owner's travel views fall from 457 ms (phase 6, every row created
  "now") to a 236 ms page in total; no single query is over 22 ms. No change needed.
- Slowest staff-facing page: a manager's free-text enquiry search (79 ms) — `requirement ILIKE` has no trigram
  index; acceptable at this size (re-check when a branch passes ~20k enquiries).
- Query counts do not depend on data size (same counts at 600 and 50,000 customers). They are enforced per role
  by `tests/test_performance_smoke.py` on generated data (pages, travel enquiry detail, quote → contact →
  confirm booking → payment writes).

## Load testing

### Phase 30 local smoke run

On 2026-12-04 the standard k6 staff scenario passed at **10 concurrent virtual users**.
Gunicorn, PostgreSQL 17 and the generator ran in separate containers on one Docker Desktop host,
on an internal network with no published database or web ports. The web container used three
workers, 2 CPUs and a 1,200 MiB limit. The generated dataset contained 1,200 customers and
1,396 enquiries. The scenario used a 12-second ramp and 60-second hold over internal HTTP.

| Requests | Failed | Checks passed | Successful writes | Read p95 | Write p95 | Login p95 |
|---:|---:|---:|---:|---:|---:|---:|
| 148 | 0 | 130/130 | 8 | 253.34 ms | 202.23 ms | 2.59 s |

This smoke run exercised mixed CRM reads and writes. The representative capacity run still
requires the reference server, its normal HTTPS setup, a separate load generator and the
1,000-user workload. The 1,000-user target remains unverified.

Kit: `loadtests/` (see its README). k6 (`grafana/k6` Docker image, approved 2026-11-26) drives the real install
(Ubuntu 24.04, PostgreSQL 16, Gunicorn, Caddy HTTPS) in a container on an internal Docker network with no
internet, loaded with `generate_load_data`. Each virtual user is one logged-in staff member doing a normal mix of
reads and writes with 3–10 s think time.

**Reference server: not available yet.** The user approved laptop/Docker runs only (2026-11-26); those results
are below and are **not capacity evidence** (server and load generator share one laptop). The 1,000-user target
stays open until the same kit is run against the reference server.

### 2026-11-26 — Laptop run (not capacity evidence)

Environment: Apple M1, 8 GB RAM, shared with other Docker projects (~1 GB). Docker VM 8 CPUs / 4 GB. Server
container (arm64 Ubuntu 24.04, PostgreSQL 16 **default config**, Gunicorn 9 sync workers, Caddy HTTPS) limited to
4 CPUs / 1.7 GB; k6 container 3 CPUs / 1 GB. Data: 50,000 customers, 20 branches, 500 sales staff; one login per
virtual user; 1 min ramp, 3 min hold, 3–10 s think time. Commit 25cda0d.

| Users | req/s | read p50 ms | read p95 ms | read p99 ms | write p95 ms | login p95 ms | failed requests | checks ok | server CPU peak (of 400%) | server RAM peak |
|---|---|---|---|---|---|---|---|---|---|---|
| 50 | 7.2 | 40 | 103 | 247 | 80 | 980 | 0.00% | 99.89% | 99% | 703 MiB |
| 100 | 14.6 | 33 | 91 | 283 | 78 | 765 | 0.00% | 99.97% | 201% | 736 MiB |

Notes:
- Stopped at 100 users on the user's instruction ("abhi user add mat karo"); 250/500 not run. An earlier attempt
  at 1,000 users (against an already removed server) drove the laptop into swap, so this machine cannot test that
  level at all while other projects run.
- 100 users used about half of the 4 server CPUs at ~15 req/s with p95 under 100 ms; latency did not rise from 50
  to 100 users. A straight-line guess is not a capacity claim.
- Login p95 (0.8–1 s) is PBKDF2 password hashing, once per session, by design.
- 3 of 529 writes (0.6%) were rejected by the app's own form checks (stale page / changed in the meantime or a
  validation message); k6 does not keep the response, so the exact message is not known — to be checked on the
  reference server run with response logging.
- A discarded first run is not included: k6 reset cookies every iteration, so 90% of its requests were login
  pages (fixed with `noCookiesReset`).

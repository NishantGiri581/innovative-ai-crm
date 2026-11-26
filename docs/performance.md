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

## Load testing

Not started. Planned for phase 8 with k6 at 50 / 100 / 250 / 500 / 1,000 virtual users on an
approved reference server.

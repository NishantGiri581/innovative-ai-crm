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

## Load testing

Not started. Planned for phase 8 with k6 at 50 / 100 / 250 / 500 / 1,000 virtual users on an
approved reference server.

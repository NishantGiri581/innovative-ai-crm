# Architecture — Innovative Ai CRM

Status: Phase 2 (customers). This document grows with each phase.

## Deployment model

- **One installation = one customer business = one PostgreSQL database.** The `Business`
  table holds exactly one row (DB check constraint `business_singleton`).
- A business has many **branches**. Staff are assigned to branches.
- Server: Ubuntu LTS (v1 official target). Staff use any modern browser over the office LAN.
  Gunicorn (app) behind Caddy (HTTPS, static files), managed by systemd. *(Ops files arrive in phase 7.)*
- **Offline by design:** no CDN, web fonts, telemetry, external APIs or hosted auth. Enforced by
  `tests/test_offline_assets.py`.

## Stack (pinned in `uv.lock`)

| Component | Version | License |
|---|---|---|
| Python | 3.12–3.14 (dev: 3.13) | PSF |
| Django | 5.2.19 (LTS) | BSD-3-Clause |
| psycopg (binary) | 3.3.9 | LGPL-3.0 (dynamic linking; notice required in release) |
| asgiref | 3.13.0 | BSD-3-Clause |
| sqlparse | 0.6.1 | BSD-3-Clause |
| PostgreSQL | 16 on Ubuntu 24.04 (dev: 15) | PostgreSQL License |

Dev-only: pytest, pytest-django, ruff (MIT/BSD). Full notices file is produced in phase 9.

## Code layout

```
config/            settings (base/dev/test/prod), urls, wsgi, tiny .env loader (config/env.py)
apps/organizations Business (singleton) and Branch
apps/accounts      User (role + branches), login throttle, permissions, staff management
apps/audit         AuditEvent model + record_event() service + owner audit page
apps/customers     Customer, phone normalization, scoped selectors, services (create/update/merge)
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
| Duplicate review and merge | all | within own branches | – (403) |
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

## Authentication and account recovery

- Django session auth (DB sessions), CSRF on every form, logout is POST-only.
- Usernames are case-insensitive (`Lower(username)` unique constraint).
- Passwords: Django PBKDF2, minimum length 10, common/numeric/similarity validators.
- **Login throttling** (`apps/accounts/throttle.py`), stored in PostgreSQL so it works across
  Gunicorn workers with no extra service: 5 failures per username or 30 per IP within 15 min
  → locked for the rest of the window (HTTP 429). While locked, credentials are not checked at all.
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
Phase 2: `customer.created`, `customer.updated`, `customer.reassigned`, `customer.merged`
(long text fields such as notes are recorded as “changed”, not copied).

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

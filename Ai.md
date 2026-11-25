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

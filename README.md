# Innovative Ai CRM

A lightweight, self-hosted CRM for Tour & Travel businesses.
Runs fully offline on an office LAN: Django 5.2 LTS, PostgreSQL, server-rendered pages,
local CSS only. Optional external integrations remain disabled until explicitly configured.

> Status: **Phase 18 supplier costing implemented, not pushed** — supplier costs are manually
> recorded in the quotation currency, with cost-plus markup and no automatic FX or live supplier calls.
> Phase 17 quotation revisions are pushed; configured email is queued only for a selected shared/
> accepted version, but live SMTP delivery has not been verified. Phases 13–17 are pushed.
> The 1,000-concurrent-user target still
> needs a run on a real reference server (see `docs/performance.md`).
> See [Ai.md](Ai.md) for the full project journal.

## Documentation

| Doc | For |
|---|---|
| [docs/architecture.md](docs/architecture.md) | How the app is built: roles/permissions, data model, concurrency |
| [docs/installation.md](docs/installation.md) | Installing on a customer's Ubuntu 24.04 server (offline, HTTPS, backups) |
| [docs/release.md](docs/release.md) | Cutting and publishing a versioned release bundle |
| [docs/performance.md](docs/performance.md) | Query profiling and load-test results |
| [docs/demo.md](docs/demo.md) | A live demo script using `seed_demo`'s fictional data (Hinglish) |
| [loadtests/README.md](loadtests/README.md) | Running the k6 load-test kit |

## Local development (macOS / Linux)

Prerequisites: Python 3.12+, [uv](https://docs.astral.sh/uv/), PostgreSQL 15+ running locally.

```bash
# 1. Install pinned dependencies into .venv (needs internet once)
uv sync --locked

# 2. Create a database role and database (role needs CREATEDB so tests can make a test DB)
createuser --createdb --pwprompt crm_dev
createdb -O crm_dev innovative_crm_dev

# 3. Configure
cp .env.example .env        # then set DJANGO_SECRET_KEY and DATABASE_PASSWORD

# 4. Create tables and the first Owner account (asks for a password)
uv run python manage.py migrate
uv run python manage.py setup_business --business "My Holidays" --owner owner

# 5. Run
uv run python manage.py runserver 127.0.0.1:8000
```

Open http://127.0.0.1:8000 and log in as the owner.

## Checks

```bash
uv run ruff check . && uv run ruff format --check .
uv run python manage.py check
uv run python manage.py makemigrations --check --dry-run
uv run pytest
```

The same steps run in `.github/workflows/ci.yml`.

## Useful commands

| Command | Purpose |
|---|---|
| `manage.py setup_business` | First install: business, first branch, first Owner |
| `manage.py reset_owner_password <user>` | Owner lost their password (server console) |
| `manage.py purge_login_attempts` | Clean old failed-login records (daily) |
| `manage.py purge_import_previews` | Clean stale CSV import previews (daily) |
| `manage.py seed_demo` | Load fictional demo data for exploring the CRM — see [docs/demo.md](docs/demo.md) |
| `manage.py generate_load_data` | Bulk fictional dataset for performance/load testing (test installs only) |
| `manage.py perf_profile` | Time the main pages per role on the current database |

## Production

For installing on a customer's own server (offline, Ubuntu 24.04, HTTPS, encrypted backups, upgrades), see
[docs/installation.md](docs/installation.md). For cutting a versioned release bundle, see
[docs/release.md](docs/release.md).

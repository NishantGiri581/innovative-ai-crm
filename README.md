# Innovative Ai CRM

A lightweight, self-hosted CRM for showrooms, coaching institutes and agencies.
Runs fully offline on an office LAN: Django 5.2 LTS, PostgreSQL, server-rendered pages,
local CSS only. No cloud services, external APIs or telemetry.

> Status: **Phase 1 of 10** — foundation, login, roles, branches, staff management, audit.
> See [Ai.md](Ai.md) for the project journal and [docs/architecture.md](docs/architecture.md).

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
uv run python manage.py setup_business --business "My Showroom" --owner owner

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

Production install, backup/restore, demo and performance docs are added in later phases.

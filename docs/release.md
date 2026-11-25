# Release process — Innovative Ai CRM

## Pipelines

| Workflow | Trigger | What it does | Deploys? |
|---|---|---|---|
| `ci.yml` | push to `main`, pull requests, manual | Lint, Django checks, `check --deploy` (prod settings), migration consistency, migrations on PostgreSQL 16, full test suite | No |
| `release.yml` | push of tag `vX.Y.Z` (or manual dry run) | Re-runs CI, builds the offline bundle, verifies checksums, uploads it as an artifact and (for tags) creates a **draft** GitHub Release | **No** |

Everything also runs locally without GitHub:

```bash
uv run ruff check . && uv run ruff format --check .
uv run python manage.py check && uv run python manage.py makemigrations --check --dry-run
uv run pytest
ops/scripts/build_release.sh 0.3.0     # needs a clean working tree and matching pyproject version
```

## Cutting a release (needs explicit approval each time)

1. Update `version` in `pyproject.toml`, run `uv lock`, commit, and make sure CI is green on `main`.
2. Tag and push: `git tag v0.3.0 && git push origin v0.3.0`.
3. Wait for the *Release* workflow; review the draft release (notes, bundle, `SHA256SUMS`), then publish.

## Bundle contents (`innovative-ai-crm-X.Y.Z.tar.gz`)

- Application code at the tagged commit (no `.env`, no CI or agent files)
- `requirements.txt` — locked runtime dependencies **with hashes**
- `wheels/` — Linux x86_64 / CPython 3.12 wheels for every runtime dependency (offline install)
- `THIRD_PARTY_NOTICES.md`, `RELEASE_NOTES.md`

Offline installation on Ubuntu 24.04 (`pip install --no-index --find-links wheels -r requirements.txt`)
is **not yet verified** on the target OS; it is an acceptance check of phase 7/9 and must pass before
offline install support is claimed.

## Deploying to a customer (manual, per customer, approved each time)

Documented fully in phase 7 (`docs/installation.md`). Outline: verify `SHA256SUMS` → take a database
backup → install the new bundle beside the old one → `migrate` → restart services → smoke check →
roll back with the documented recovery procedure if anything fails.

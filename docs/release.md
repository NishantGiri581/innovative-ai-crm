# Release process — Innovative Ai CRM

## Pipelines

| Workflow | Trigger | What it does | Deploys? |
|---|---|---|---|
| `ci.yml` | push to `main`, pull requests, manual | Lint, Django checks, `check --deploy` (prod settings), migration consistency, migrations on PostgreSQL 16, full test suite | No |
| `release.yml` | push of tag `vX.Y.Z` (or manual dry run) | Re-runs CI, runs the **offline install acceptance test** (Ubuntu 24.04, no network: install, HTTPS, backup/restore, upgrade, failed-upgrade rollback), builds the bundle (licence gate included), verifies checksums, uploads it as an artifact and (for tags) creates a **draft** GitHub Release | **No** |

All third-party actions are pinned to commit SHAs (the tag is in a comment). To update one, resolve the new tag
with `gh api repos/OWNER/ACTION/commits/TAG --jq .sha` and replace the SHA in both workflows.

Everything also runs locally without GitHub:

```bash
uv run ruff check . && uv run ruff format --check .
uv run python manage.py check && uv run python manage.py makemigrations --check --dry-run
uv run pytest
ops/scripts/build_release.sh 0.3.0     # needs a clean working tree and matching pyproject version
```

## Cutting a release (needs explicit approval each time)

### Checklist

| # | Gate | How | Who |
|---|---|---|---|
| 1 | Approval to release this version | Written approval from the owner of the product | Owner |
| 2 | Version bumped | `version` in `pyproject.toml`, `uv lock`, commit | Developer |
| 3 | CI green on `main` | lint, checks, migrations on PostgreSQL 16, full tests incl. performance smoke | GitHub |
| 4 | Offline install acceptance | `ops/test/run_docker_test.sh` locally **and** the `acceptance` job in `release.yml` | Developer / GitHub |
| 5 | Licence gate passes | `build_release.sh` stops on an unknown/disallowed licence or an unreviewed native library | Build |
| 6 | Licences linked, not reproduced | Review the "Licences referenced by link" list in `THIRD_PARTY_NOTICES.md` (MIT Kerberos, com_err, Cyrus SASL — inside psycopg-binary) | Owner / legal |
| 7 | Release notes read | `RELEASE_NOTES.md` in the draft release: migrations, upgrade notes, known issues | Developer |
| 8 | Draft reviewed and published | Bundle, `SHA256SUMS`, notes; publish by hand | Owner |
| 9 | Customer upgrades | Per customer, approved each time: `docs/installation.md` §6 | Installer |

Known open items before claiming the 1,000-user target: a load test on the reference server (`loadtests/README.md`
§3); laptop numbers are in `docs/performance.md` and are not capacity evidence.

### Steps

1. Update `version` in `pyproject.toml`, run `uv lock`, commit, and make sure CI is green on `main`.
2. Tag and push: `git tag v0.3.0 && git push origin v0.3.0`.
3. Wait for the *Release* workflow (CI → acceptance → build); review the draft release (notes, bundle,
   `SHA256SUMS`, `THIRD_PARTY_NOTICES.md`), then publish.

## Bundle contents (`innovative-ai-crm-X.Y.Z.tar.gz`)

- Application code at the tagged commit (no `.env`, no CI or agent files)
- `requirements.txt` — locked runtime dependencies **with hashes**
- `wheels/` — Linux x86_64 / CPython 3.12 wheels for every runtime dependency (offline install)
- `THIRD_PARTY_NOTICES.md` — every bundled package and the native libraries inside binary wheels, with the
  full licence texts (from the wheels, and from `ops/licenses/` for native libraries)
- `RELEASE_NOTES.md`, `ARCH` (wheel architecture; `install.sh` refuses a bundle for another CPU)
- Not included: `.github/`, `.claude/`, `loadtests/`

Offline installation on Ubuntu 24.04 is exercised by `ops/test/run_docker_test.sh` (container with no
network; see `docs/installation.md` §8). `SHA256SUMS` proves a bundle is intact, not who built it: hand
bundles over only through a trusted channel.

## Deploying to a customer (manual, per customer, approved each time)

See `docs/installation.md` §6. Outline: verify `SHA256SUMS` → take a database
backup → install the new bundle beside the old one → `migrate` → restart services → smoke check →
roll back with the documented recovery procedure if anything fails.

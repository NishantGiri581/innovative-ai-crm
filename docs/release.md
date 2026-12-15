# Release process — Business CRM

## Pipelines

| Workflow | Trigger | What it does | Deploys? |
|---|---|---|---|
| `ci.yml` | push to `main`, pull requests, manual | Lint, Django checks, `check --deploy` (prod settings), migration consistency, migrations on PostgreSQL 16, full test suite | No |
| `vercel.yml` | successful CI run on `main`, manual | Applies production migrations when the `PRODUCTION_DATABASE_URL` Actions secret is set, then deploys the existing Vercel project | Yes |
| `release.yml` | push of tag `vX.Y.Z` (or manual dry run) | Four jobs, each depending on the last: `test` (re-runs CI) → `build` (builds the bundle once, licence gate included, read-only token) → `acceptance` (**offline install acceptance test** of that exact bundle: Ubuntu 24.04, no network — install, HTTPS, backup/restore, upgrade, failed-upgrade rollback) → `publish` (tags only: creates a **draft** GitHub Release from the same bundle bytes that passed acceptance) | **No** |

Only the `publish` job can write to the repo (`contents: write`, to create the draft release); every other job
is `contents: read`, and `actions/checkout` runs with `persist-credentials: false` so no token sits around while
third-party tools (pip, etc.) run. `publish` also runs under the `release` GitHub Environment — configure it once
in **Settings → Environments → release** with required reviewers, so a tag push drafts a release only after a
person approves that run.

All third-party actions are pinned to commit SHAs, with the exact version in a comment (e.g. `# v4.4.0`, not a
moving major tag). To update one, resolve the new tag with `gh api repos/OWNER/ACTION/commits/TAG --jq .sha` —
confirm it against `gh api repos/OWNER/ACTION/tags --jq '.[] | select(.commit.sha=="<sha>") | .name'` — and
replace the SHA + comment everywhere it appears. `pip` (used by `build_release.sh` to download wheels) is
pinned the same way (`--from pip==X.Y`).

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
| 6 | Licence gate output reviewed once | `THIRD_PARTY_NOTICES.md` reproduces every licence in full (vendored from upstream in `ops/licenses/`), incl. the native libraries inside psycopg-binary (MIT Kerberos, com_err, Cyrus SASL, OpenLDAP, OpenSSL, libpq) and the LGPL-2.1 source-availability statement; skim it once per release for anything new | Owner / legal |
| 7 | Release notes read | `RELEASE_NOTES.md` in the draft release: migrations, upgrade notes, known issues | Developer |
| 8 | Draft reviewed and published | Bundle, `SHA256SUMS`, notes; publish by hand | Owner |
| 9 | Customer upgrades | Per customer, approved each time: `docs/installation.md` §6 | Installer |

Known open items before claiming the 1,000-user target: a load test on the reference server (`loadtests/README.md`
§3); laptop numbers are in `docs/performance.md` and are not capacity evidence.

CI audits the locked dependencies and uploads the runtime CycloneDX SBOM as an artifact.
The release bundle does not include the CI artifact.

Known pipeline gaps:
- `SHA256SUMS` is not signed; nothing proves *who* built a bundle, only that it is intact.
- `v*` tags are not protected by a branch/tag ruleset — anyone who can push a tag can trigger `release.yml`
  (the `release` environment's required reviewers are the actual gate on publishing).
- `postgres:16` (CI service) and `ubuntu:24.04` (acceptance test image) are pinned by tag, not digest.

### Steps

1. Update `version` in `pyproject.toml`, run `uv lock`, commit, and make sure CI is green on `main`.
2. Tag and push: `git tag v0.3.0 && git push origin v0.3.0`.
3. Watch the *Release* workflow (`test` → `build` → `acceptance` → `publish`); `publish` waits for approval
   in the `release` environment if reviewers are configured. Review the draft release (notes, bundle,
   `SHA256SUMS`, `THIRD_PARTY_NOTICES.md`), then publish it by hand.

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

## Integrations — what each one needs before it can go live

`apps.integrations` (see `docs/architecture.md`) is where every external connection lives. The
website enquiry form needs nothing external and works today. Everything else needs a decision
and/or a paid account from the business owner before any code is wired to a real provider —
none of the below has been provisioned, and none will be without asking first:

| Integration | Needs from the owner before it can be built live |
|---|---|
| WhatsApp Business | **Code done** (`apps/integrations/providers/whatsapp.py`, Meta Cloud API). Still needed: real `WHATSAPP_*` values in `crm.env`; at least one **approved** message template (name + exact variable order) for template sends; a public HTTPS URL for the webhook (a deployment decision, not done) if incoming messages should reach the CRM |
| Facebook/Instagram Lead Ads | A Meta Business account, a connected Facebook Page, access to the Lead Ads forms, and (for anything beyond manual CSV export from Meta) Meta App Review |
| Email | An SMTP account or a transactional email provider (e.g. Amazon SES, Postmark, SendGrid) and a sending domain with SPF/DKIM |
| Google Calendar | A Google Cloud project, an OAuth consent screen (verified, if used by more than a handful of test accounts), and which staff calendars to sync |
| Razorpay | Payment-link and signed-webhook code is implemented but has only mocked provider tests. It remains disabled unless `RAZORPAY_ENABLED=true` and `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, and `RAZORPAY_WEBHOOK_SECRET` are set in the protected server environment. Going live still requires an owner-provisioned merchant account with KYC, a public HTTPS webhook reachability decision, a reconciliation owner, and sandbox/provider acceptance. Uncertain link creation requires an owner to check the provider dashboard before retrying or releasing the reserved balance. Do not treat it as production-verified. |
| Tally | An isolated test company on the target TallyPrime version, the actual Sales voucher numbering settings, and the chart/GST ledger mapping |
| Zoho Books | A Zoho Books India test organization, a scoped OAuth client, and verified item, account, contact and tax IDs |
| Cloud telephony | A provider account (e.g. Exotel, Knowlarity, Twilio — whichever serves the business's market) and, if call recording is wanted, the legal notice/consent text to play |
| Travel supplier APIs | Which supplier/GDS (e.g. a specific hotel aggregator, a flight GDS) and its developer/partner account |
| AI quotation drafting | Whether a locally-run model is available/approved, or a cloud LLM API key, and confirmation that enquiry data may be sent to it |

The durable outbox (`OutboundTask`) and inbox (`InboundEvent`) are provider-agnostic and already
built; adding a provider is writing one adapter function (`apps/integrations/adapters.py`) plus
its credentials as environment variables — never in the database or in git.

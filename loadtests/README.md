# Load and performance tests

Audience: developers and whoever runs the acceptance test on a reference server. Nothing here ships to customers'
daily use; all data is fictional.

| Tool | What it answers | Where it runs |
|---|---|---|
| `manage.py generate_load_data` | A big, realistic database (default 50,000 customers, 24 months) | Test/demo installs only |
| `manage.py perf_profile` | Which page/query is slow, per role (in-process, no network) | Same |
| `tests/test_performance_smoke.py` | Query counts stay bounded on full pages (runs in CI) | pytest |
| `loadtests/run_local.sh` + `k6/crm.js` | How many logged-in staff the real stack serves, and at what latency | Docker on a laptop, or against a reference server |

The generator and the profiler refuse to run unless `DEBUG` is on or `CRM_ALLOW_DEMO_SEED=true` — never set that
on a customer's live server.

## 1. Profile pages on a big database (laptop)

```bash
createdb -O crm_dev innovative_crm_load
DATABASE_NAME=innovative_crm_load uv run python manage.py migrate
CRM_LOAD_PASSWORD='choose-one-10+chars' DATABASE_NAME=innovative_crm_load uv run python manage.py generate_load_data
DATABASE_NAME=innovative_crm_load uv run python manage.py perf_profile
```

Options: `--customers`, `--branches`, `--sales`, `--months`, `--seed`. The dev database is not touched.

## 2. Load test on the real stack (Docker)

```bash
loadtests/run_local.sh                                   # 50, 100, 250, 500, 1000 users, 3 min each
VUS_LEVELS="50 250" HOLD=2m loadtests/run_local.sh       # shorter
```

It builds a bundle from HEAD (commit first), installs it with `install.sh` in Ubuntu 24.04 on an **internal Docker
network (no internet)**, runs `generate_load_data`, then runs k6 at each level. On Apple Silicon both run natively
(arm64 bundle via `CRM_BUNDLE_ARCH=aarch64`; customer servers stay x86_64). Results go to
`loadtests/results/<timestamp>/` (git-ignored): `SUMMARY.md`, k6 output, JSON summaries and server CPU/RAM samples.
Copy the summary table into `docs/performance.md`.

Container limits (override with env): server `SERVER_CPUS=4 SERVER_MEM=1700m` (Gunicorn workers `LOAD_WORKERS`, default 2 × CPUs + 1), k6
`K6_CPUS=3 K6_MEM=1000m`.

**Laptop results are not capacity evidence**: the load generator, the server and Docker's VM share the same
machine.

## 3. On a reference server (capacity acceptance)

1. Install the normal x86_64 bundle with `install.sh` on the reference server (dedicated, not a customer's).
2. Append `CRM_ALLOW_DEMO_SEED=true` to `/etc/innovative-crm/crm.env`, then
   `printf '%s\n' "$PW" | sudo .../manage.sh generate_load_data --password-stdin` and restart the CRM.
3. From a **separate machine** on the same LAN:
   `docker run --rm -i -e BASE=https://crm.office.lan -e PASSWORD="$PW" -e VUS=1000 grafana/k6 run - < loadtests/k6/crm.js`
4. Record server specs, PostgreSQL settings and the k6 summary in `docs/performance.md`. Wipe the server afterwards.

## What a virtual user does

Logs in once as `load.owner` (1 in 50), `load.managerNN` (1 in 10) or `load.salesNNN`, then repeats with 3–10 s
think time: home dashboard, follow-ups (today/overdue), customer search by phone digits and name, enquiry list →
detail, pipeline board, assistant travel questions, business dashboard (owner/manager), and writes — add a note,
record a call with the next follow-up, create a travel enquiry (~15% of actions). Pass criteria (k6 thresholds):
under 1% failed requests, 99% of checks pass, read p95 < 1 s, write p95 < 1.5 s.

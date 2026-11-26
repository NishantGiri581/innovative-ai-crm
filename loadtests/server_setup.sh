#!/usr/bin/env bash
# Runs INSIDE the Ubuntu 24.04 load-test container (internal Docker network, no internet).
# Installs the bundle from /bundle exactly as on a customer server, then fills it with load data.
# Env: CRM_LOAD_PASSWORD, LOAD_CUSTOMERS, LOAD_BRANCHES, LOAD_SALES.
set -euo pipefail
echo "127.0.0.1 $(hostname)" >> /etc/hosts
BUNDLE=$(ls /bundle/innovative-ai-crm-*.tar.gz)
VERSION=$(basename "$BUNDLE" .tar.gz | sed 's/innovative-ai-crm-//')
mkdir -p /tmp/unpack && tar -xzf "$BUNDLE" -C /tmp/unpack
bash "/tmp/unpack/innovative-ai-crm-$VERSION/ops/scripts/install.sh" "$BUNDLE" --hostname crm.load.lan >/tmp/install.log 2>&1 \
  || { tail -30 /tmp/install.log; exit 1; }
echo "Installed $VERSION"
# A dedicated test install: allow the load-data generator (never set this on a customer server).
echo "CRM_ALLOW_DEMO_SEED=true" >> /etc/innovative-crm/crm.env
# Every simulated user logs in from the k6 container's single IP; the per-IP login limit (30 attempts in the
# window, counted before the password check) would lock out valid logins. Test install only.
echo "CRM_LOGIN_MAX_FAILURES_PER_IP=100000" >> /etc/innovative-crm/crm.env
# install.sh sizes Gunicorn from nproc (the whole Docker VM); match the CPUs this container is limited to.
if [[ -n "${LOAD_WORKERS:-}" ]]; then
  sed -i "s/^GUNICORN_WORKERS=.*/GUNICORN_WORKERS=$LOAD_WORKERS/" /etc/innovative-crm/crm.env
fi
# manage.sh runs commands with a clean environment, so the password goes in on stdin.
printf '%s\n' "$CRM_LOAD_PASSWORD" | /opt/innovative-crm/current/ops/scripts/manage.sh generate_load_data --password-stdin \
  --customers "${LOAD_CUSTOMERS:-50000}" --branches "${LOAD_BRANCHES:-10}" --sales "${LOAD_SALES:-100}"
# shellcheck disable=SC1091
source /opt/innovative-crm/current/ops/scripts/lib.sh
svc restart innovative-crm
wait_healthy 60
echo "Server ready: CPU/RAM limits set by docker run (nproc here shows the whole VM: $(nproc) CPUs), workers=$(sed -n 's/^GUNICORN_WORKERS=//p' /etc/innovative-crm/crm.env), PostgreSQL $(pg_version) (default config)"

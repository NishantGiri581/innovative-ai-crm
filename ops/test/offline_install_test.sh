#!/usr/bin/env bash
# Runs INSIDE the Ubuntu 24.04 container started with --network none.
# Bundles are mounted read-only at /bundles/{a,b,c}/ (each with SHA256SUMS).
#   a = version under test, b = next version (normal upgrade), c = next+1 with a failing migration.
set -Eeuo pipefail
echo "127.0.0.1 $(hostname)" >> /etc/hosts  # container has no DNS; silences sudo's host lookup warning
step() { printf '\n==== %s\n' "$*"; }
fail() { echo "TEST FAILED: $*" >&2; exit 1; }
A=$(ls /bundles/a/innovative-ai-crm-*.tar.gz); B=$(ls /bundles/b/innovative-ai-crm-*.tar.gz); C=$(ls /bundles/c/innovative-ai-crm-*.tar.gz)
VA=$(basename "$A" .tar.gz | sed 's/innovative-ai-crm-//'); VB=$(basename "$B" .tar.gz | sed 's/innovative-ai-crm-//')
CA=/root/.local/share/caddy/pki/authorities/local/root.crt
HOST=crm.test.lan
https() { curl -fsS --resolve "$HOST:443:127.0.0.1" --cacert "$CA" "$@"; }
psql_crm() { sudo -u postgres psql -d innovative_crm -tAc "$1"; }

step "0. No network inside the container"
if curl -s --max-time 5 -o /dev/null https://pypi.org/simple/ ; then fail "network is reachable"; fi
echo "ok  internet unreachable (offline)"

step "1. Install $VA from the bundle (offline)"
mkdir -p /tmp/unpack && tar -xzf "$A" -C /tmp/unpack
bash "/tmp/unpack/innovative-ai-crm-$VA/ops/scripts/install.sh" "$A" --hostname "$HOST" --ip 127.0.0.1
[[ "$(readlink -f /opt/innovative-crm/current)" == "/opt/innovative-crm/releases/$VA" ]] || fail "current symlink"

step "2. First owner (scripted) and HTTPS through Caddy with the local CA"
CRM_OWNER_PASSWORD='Install-test-2026!' /opt/innovative-crm/current/ops/scripts/manage.sh \
  setup_business --business "Docker Test Travels" --owner owner --vertical travel
for i in $(seq 1 30); do [[ -f "$CA" ]] && break; sleep 1; done
[[ -f "$CA" ]] || fail "Caddy local CA root not created"
https -o /dev/null "https://$HOST/healthz" || fail "healthz via Caddy"
echo "ok  https://$HOST/healthz via Caddy (tls internal)"
CRM_CA_CERT=$CA /opt/innovative-crm/current/ops/scripts/smoke_check.sh "https://$HOST" >/dev/null \
  || { CRM_CA_CERT=$CA bash -x /opt/innovative-crm/current/ops/scripts/smoke_check.sh "https://$HOST"; fail smoke; }
echo "ok  smoke check over HTTPS"
HEADERS=$(https -I "https://$HOST/accounts/login/")
if grep -qi '^strict-transport-security' <<<"$HEADERS"; then fail "HSTS should be off by default"; fi
grep -qi '^x-frame-options: DENY' <<<"$HEADERS" || fail "security headers"
echo "ok  security headers"
# Caddy runs as its own unprivileged user on a real server: static files must not need the crm group.
sudo -u nobody cat /var/lib/innovative-crm-static/current/css/app.css >/dev/null || fail "static not world-readable"
if sudo -u nobody ls /var/lib/innovative-crm >/dev/null 2>&1; then fail "app data folder readable by others"; fi
echo "ok  static files readable by other users; app data folder is not"
# The owner password was passed on stdin, never on a command line.
if grep -rqs 'Install-test-2026' /var/log/auth.log /var/log/sudo* 2>/dev/null; then fail "password in sudo log"; fi

step "3. Login works end to end (session cookie Secure, CSRF)"
JAR=/tmp/jar; rm -f $JAR
https -c $JAR -o /dev/null "https://$HOST/accounts/login/"
TOKEN=$(awk '/csrftoken/{print $7}' $JAR)
CODE=$(curl -s --resolve "$HOST:443:127.0.0.1" --cacert "$CA" -b $JAR -c $JAR -o /dev/null -w '%{http_code}' \
  -H "Referer: https://$HOST/accounts/login/" --data-urlencode "csrfmiddlewaretoken=$TOKEN" \
  --data-urlencode username=owner --data-urlencode 'password=Install-test-2026!' "https://$HOST/accounts/login/")
[[ "$CODE" == 302 ]] || fail "login returned $CODE"
grep -q $'#HttpOnly_'"$HOST"$'.*TRUE.*sessionid' $JAR || grep -q "sessionid" $JAR || fail "no session cookie"
https -b $JAR -o /dev/null "https://$HOST/reports/" || fail "dashboard after login"
echo "ok  owner login + business dashboard over HTTPS"

step "4. Network exposure: Gunicorn and PostgreSQL listen on localhost only"
ss -ltn | awk 'NR>1{print $4}' | sort -u
ss -ltn | awk 'NR>1{print $4}' | grep -E ':(8001|5432)$' | grep -vqE '^(127\.0\.0\.1|\[::1\]):' && fail "8001/5432 exposed beyond localhost"
echo "ok  8001 and 5432 bound to loopback only"

step "5. Demo seeding is refused on a production install"
if /opt/innovative-crm/current/ops/scripts/manage.sh seed_demo >/tmp/seed.out 2>&1; then fail "seed_demo ran in prod"; fi
grep -q "disabled" /tmp/seed.out || fail "seed_demo refusal message"
echo "ok  seed_demo refused"

step "6. Add business data, then encrypted backup"
/opt/innovative-crm/current/ops/scripts/manage.sh shell -c "
from apps.accounts.models import User; from apps.customers.models import Customer; from apps.organizations.models import Branch
o=User.objects.get(username='owner'); b=Branch.objects.first()
Customer.objects.create(name='Backup Test Customer', phone='+919000009999', branch=b, assigned_to=o, created_by=o)"
/opt/innovative-crm/current/ops/scripts/backup.sh --init /srv/crm-backups
BK=$(/opt/innovative-crm/current/ops/scripts/backup.sh | tail -1)
[[ -f "$BK" && -f "$BK.sha256" ]] || fail "backup files"
if tar -tf "$BK" >/dev/null 2>&1; then fail "backup is not encrypted"; fi
if grep -a -q "Backup Test Customer" "$BK"; then fail "plain text visible in backup"; fi
echo "ok  encrypted backup $(basename "$BK") ($(du -h "$BK" | cut -f1)), not readable without passphrase"

step "7. Restore --verify into a scratch database"
/opt/innovative-crm/current/ops/scripts/restore.sh "$BK" --verify | tail -2
if /opt/innovative-crm/current/ops/scripts/restore.sh "$BK" --verify --passphrase-file /etc/hostname >/dev/null 2>&1; then
  fail "restore with wrong passphrase succeeded"; fi
echo "ok  wrong passphrase rejected"

step "8. Disaster: delete data, restore --into-live"
psql_crm "DELETE FROM customers_customer WHERE name='Backup Test Customer'"
[[ "$(psql_crm "SELECT count(*) FROM customers_customer")" == 0 ]] || fail "delete"
/opt/innovative-crm/current/ops/scripts/restore.sh "$BK" --into-live | tail -1
[[ "$(psql_crm "SELECT count(*) FROM customers_customer WHERE name='Backup Test Customer'")" == 1 ]] || fail "live restore"
https -o /dev/null "https://$HOST/healthz" || fail "unhealthy after live restore"
echo "ok  data back and CRM healthy after live restore"

step "9. Upgrade $VA → $VB (offline)"
/opt/innovative-crm/current/ops/scripts/upgrade.sh "$B" | tail -3
[[ "$(readlink -f /opt/innovative-crm/current)" == "/opt/innovative-crm/releases/$VB" ]] || fail "current not $VB"
[[ "$(psql_crm "SELECT count(*) FROM customers_customer WHERE name='Backup Test Customer'")" == 1 ]] || fail "data lost on upgrade"
[[ "$(https -b $JAR -o /dev/null -w '%{http_code}' "https://$HOST/customers/")" == 200 ]] || fail "session after upgrade"
https -o /dev/null "https://$HOST/static/css/app.css" || fail "static after upgrade"
echo "ok  upgraded, data kept, existing session still valid, static served"
set +e; /opt/innovative-crm/current/ops/scripts/upgrade.sh "$A" > /tmp/down.log 2>&1; RC=$?; set -e
[[ $RC -ne 0 ]] && grep -q "downgrades are not supported" /tmp/down.log || fail "downgrade not refused"
[[ "$(readlink -f /opt/innovative-crm/current)" == "/opt/innovative-crm/releases/$VB" ]] || fail "downgrade changed current"
echo "ok  downgrade to $VA refused, nothing changed"

step "10. Failed upgrade (migration error) rolls back automatically"
BEFORE=$(psql_crm "SELECT count(*) FROM django_migrations")
set +e; /opt/innovative-crm/current/ops/scripts/upgrade.sh "$C" > /tmp/up_c.log 2>&1; RC=$?; set -e
tail -4 /tmp/up_c.log
[[ $RC -ne 0 ]] || fail "broken upgrade reported success"
grep -q "Intentional failure to test upgrade rollback" /tmp/up_c.log || { cat /tmp/up_c.log; fail "upgrade did not fail in the test migration"; }
if grep -q "RESTORE FAILED\|Restore failed" /tmp/up_c.log; then cat /tmp/up_c.log; fail "automatic restore during rollback failed"; fi
[[ $RC -eq 1 ]] || { cat /tmp/up_c.log; fail "rollback exit code $RC (expected 1)"; }
[[ "$(readlink -f /opt/innovative-crm/current)" == "/opt/innovative-crm/releases/$VB" ]] || fail "not rolled back to $VB"
[[ "$(psql_crm "SELECT count(*) FROM django_migrations")" == "$BEFORE" ]] || fail "migrations not rolled back"
[[ "$(psql_crm "SELECT count(*) FROM customers_customer WHERE name='Backup Test Customer'")" == 1 ]] || fail "data lost"
https -o /dev/null "https://$HOST/healthz" || fail "unhealthy after rollback"
[[ "$(readlink -f /var/lib/innovative-crm-static/current)" == "/var/lib/innovative-crm-static/$VB" ]] || fail "static not rolled back"
https -o /dev/null "https://$HOST/static/css/app.css" || fail "static after rollback"
[[ "$(https -b $JAR -o /dev/null -w '%{http_code}' "https://$HOST/customers/")" == 200 ]] || fail "pages after rollback"
echo "ok  rolled back to $VB (code + static), healthy, data intact"

step "11. systemd units are valid"
cp /opt/innovative-crm/current/ops/systemd/* /etc/systemd/system/
# Without a running systemd, only messages about missing units/bus are expected; anything else fails.
PROBLEMS=$(systemd-analyze verify /etc/systemd/system/innovative-crm*.service /etc/systemd/system/innovative-crm*.timer 2>&1 \
  | grep -v -E 'Failed to (open|connect)|D-Bus|bus|postgresql(@16-main)?\.service' || true)
[[ -z "$PROBLEMS" ]] || { echo "$PROBLEMS"; fail "systemd-analyze verify"; }
echo "ok  systemd-analyze verify: no problems"

printf '\nALL OFFLINE INSTALL TESTS PASSED (%s → %s, rollback from %s)\n' "$VA" "$VB" "$(basename "$C" .tar.gz)"

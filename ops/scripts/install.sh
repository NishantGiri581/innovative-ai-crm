#!/usr/bin/env bash
# First installation of Innovative Ai CRM on Ubuntu 24.04 LTS from an offline release bundle.
#
#   sudo ./install.sh /path/to/innovative-ai-crm-X.Y.Z.tar.gz --hostname crm.office.lan [--ip 192.168.1.20]
#
# Needs: the OS prerequisites from docs/installation.md already installed (no internet needed here),
# the bundle and its SHA256SUMS in the same folder. If it fails or is interrupted, fix the cause and run it
# again; it refuses only once an install has completed (then use upgrade.sh).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
source "$HERE/lib.sh"

BUNDLE=""; HOSTNAME_LIST=""; IPS=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --hostname) HOSTNAME_LIST="$2"; shift 2 ;;
    --ip) IPS="$2"; shift 2 ;;
    -h|--help) sed -n '2,9p' "$0"; exit 0 ;;
    *) BUNDLE="$1"; shift ;;
  esac
done
need_root
[[ -n "$BUNDLE" ]] || die "Give the bundle path."
[[ -n "$HOSTNAME_LIST" ]] || die "Give --hostname (the name staff will type, e.g. crm.office.lan)."
[[ -f "$INSTALLED_MARKER" ]] && die "Already installed ($INSTALLED_MARKER exists). Use upgrade.sh for new versions."
ops_lock
# Host names / IPs go into the Caddyfile and Django settings: allow only plain names and IPv4 addresses.
for site in $(echo "$HOSTNAME_LIST${IPS:+,$IPS}" | tr ',' ' '); do
  [[ "$site" =~ ^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$ ]] || die "Invalid host name or IP: '$site'"
done
if [[ -L "$CURRENT" ]]; then
  log "Earlier install attempt did not finish — continuing it"
  rm -f "$CURRENT"
fi

for cmd in "$PY" psql pg_ctlcluster caddy gpg curl sudo sha256sum; do
  command -v "$cmd" >/dev/null || die "Missing prerequisite: $cmd (see docs/installation.md)."
done

verify_bundle "$BUNDLE"

log "Creating system user and folders"
id "$APP_USER" >/dev/null 2>&1 || useradd --system --home-dir "$DATA_DIR" --shell /usr/sbin/nologin "$APP_USER"
install -d -o "$APP_USER" -g "$APP_USER" -m 0750 "$DATA_DIR"
install -d -o root -g "$APP_USER" -m 0750 "$CONF_DIR"
install -d -m 0755 "$APP_ROOT"

log "Preparing PostgreSQL (local socket only, peer authentication)"
svc start postgresql
svc enable postgresql
[[ "$(sudo -u postgres psql -tAc "SELECT 1 FROM pg_roles WHERE rolname='$APP_USER'")" == 1 ]] \
  || sudo -u postgres createuser "$APP_USER"
[[ "$(sudo -u postgres psql -tAc "SELECT 1 FROM pg_database WHERE datname='$DB_NAME'")" == 1 ]] \
  || sudo -u postgres createdb -O "$APP_USER" "$DB_NAME"

log "Writing configuration $ENV_FILE"
if [[ ! -f "$ENV_FILE" ]]; then
  SECRET=$("$PY" -c 'import secrets; print(secrets.token_urlsafe(50))')
  SITES="$HOSTNAME_LIST${IPS:+,$IPS}"
  ORIGINS=$(echo "$SITES" | tr ',' '\n' | sed 's/^ *//;s/ *$//' | sed 's#^#https://#' | paste -sd, -)
  WORKERS=$(( $(nproc) * 2 + 1 ))
  ( umask 077; cat > "$ENV_FILE" <<CONF
DJANGO_SETTINGS_MODULE=config.settings.prod
DJANGO_SECRET_KEY=$SECRET
DJANGO_ALLOWED_HOSTS=$SITES,localhost,127.0.0.1
DJANGO_CSRF_TRUSTED_ORIGINS=$ORIGINS
DJANGO_STATIC_BASE=$STATIC_BASE
DATABASE_NAME=$DB_NAME
DATABASE_USER=$APP_USER
DATABASE_PASSWORD=unused-peer-auth
DATABASE_HOST=/var/run/postgresql
DATABASE_PORT=5432
CRM_TRUST_X_FORWARDED_FOR=true
CRM_TIME_ZONE=Asia/Kolkata
GUNICORN_WORKERS=$WORKERS
CONF
  )
  chown root:"$APP_USER" "$ENV_FILE"; chmod 0640 "$ENV_FILE"
fi

log "Installing release from the bundle (offline)"
RELEASE=$(stage_release "$BUNDLE")

log "Database migrations and static files"
MANAGE_RELEASE="$RELEASE" manage migrate --noinput
MANAGE_RELEASE="$RELEASE" manage collectstatic --noinput >/dev/null
MANAGE_RELEASE="$RELEASE" manage check --deploy --fail-level ERROR

log "Web server (Caddy, local HTTPS)"
SITES_CADDY=$(echo "$HOSTNAME_LIST${IPS:+,$IPS}" | tr ',' '\n' | sed 's/^ *//;s/ *$//' | paste -sd, - | sed 's/,/, /g')
if [[ -f /etc/caddy/Caddyfile ]] && ! grep -q "Innovative Ai CRM" /etc/caddy/Caddyfile; then
  cp -p /etc/caddy/Caddyfile "/etc/caddy/Caddyfile.before-crm-$(date +%Y%m%d-%H%M%S)"
  log "Existing /etc/caddy/Caddyfile saved as /etc/caddy/Caddyfile.before-crm-*"
fi
sed "s|__CRM_SITES__|$SITES_CADDY|; s|__CRM_STATIC__|$STATIC_CURRENT|" "$RELEASE/ops/caddy/Caddyfile.template" \
  > /etc/caddy/Caddyfile.new
caddy validate --config /etc/caddy/Caddyfile.new >/dev/null
mv /etc/caddy/Caddyfile.new /etc/caddy/Caddyfile

activate_release "$RELEASE"
if has_systemd; then
  install_units "$RELEASE"
  systemctl enable --now innovative-crm.service innovative-crm-maintenance.timer innovative-crm-outbox.timer
  systemctl reload-or-restart caddy
else
  svc start innovative-crm
  svc start caddy
fi

wait_healthy 40 || die "The CRM did not become healthy. Check: journalctl -u innovative-crm (then re-run this script)"
"$RELEASE/ops/scripts/smoke_check.sh" >/dev/null || die "Smoke check failed (re-run: $RELEASE/ops/scripts/smoke_check.sh)"
date -Is > "$INSTALLED_MARKER"
log "Installed $(basename "$RELEASE"). CRM is healthy."
cat <<NEXT

Next steps:
  1. Create the business and first owner:
       sudo $CURRENT/ops/scripts/manage.sh setup_business --business "Your Business" --owner owner
  2. Set up encrypted backups to a separate disk/NAS mount (not this server's disk), e.g.:
       sudo $CURRENT/ops/scripts/backup.sh --init /mnt/crm-backups
  3. Trust the local certificate on each staff device (docs/installation.md, "LAN HTTPS").
  4. Open https://$(echo "$HOSTNAME_LIST" | cut -d, -f1)
NEXT

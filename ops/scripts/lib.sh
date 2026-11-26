#!/usr/bin/env bash
# Shared helpers for the Innovative Ai CRM ops scripts. Sourced, not executed.
set -euo pipefail
# Make `set -e` apply inside $(...) too — otherwise a failing step in a function whose output is
# captured (e.g. stage_release) would be ignored and the install would carry on.
shopt -s inherit_errexit

APP_ROOT=/opt/innovative-crm
RELEASES="$APP_ROOT/releases"
CURRENT="$APP_ROOT/current"
CONF_DIR=/etc/innovative-crm
ENV_FILE="$CONF_DIR/crm.env"
BACKUP_CONF="$CONF_DIR/backup.env"
DATA_DIR=/var/lib/innovative-crm
STATIC_DIR="$DATA_DIR/static"
APP_USER=crm
DB_NAME=innovative_crm
PY=${CRM_PYTHON:-python3.12}

log() { printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*"; }
die() { log "ERROR: $*" >&2; exit 1; }
need_root() { [[ $EUID -eq 0 ]] || die "Run as root (sudo)."; }

has_systemd() { [[ -d /run/systemd/system ]]; }

# Run a Django management command as the app user with the production environment.
manage() {
  local release=${MANAGE_RELEASE:-$CURRENT}
  # Clean environment; only CRM_OWNER_PASSWORD may be passed through (for scripted first setup).
  sudo -u "$APP_USER" env -i PATH=/usr/bin:/bin HOME="$DATA_DIR" ${CRM_OWNER_PASSWORD:+CRM_OWNER_PASSWORD="$CRM_OWNER_PASSWORD"} \
    bash -c "set -a; source '$ENV_FILE'; set +a; cd '$release' && exec .venv/bin/python manage.py \"\$@\"" _ "$@"
}

# Service control. Uses systemd on a real server; falls back to direct process control in
# containers without systemd (used only by the automated install test in ops/test/).
svc() {
  local action=$1 name=$2
  if has_systemd; then
    systemctl "$action" "$name"
    return
  fi
  case "$name:$action" in
    postgresql:start|postgresql:restart) pg_ctlcluster "$(pg_version)" main start || true ;;
    postgresql:stop) pg_ctlcluster "$(pg_version)" main stop || true ;;
    innovative-crm:start|innovative-crm:restart)
      pkill -f 'gunicorn config.wsgi' 2>/dev/null || true; sleep 1
      sudo -u "$APP_USER" env -i PATH=/usr/bin:/bin HOME="$DATA_DIR" bash -c \
        "set -a; source '$ENV_FILE'; set +a; cd '$CURRENT' && exec .venv/bin/gunicorn config.wsgi:application \
         --bind 127.0.0.1:8001 --workers \${GUNICORN_WORKERS:-2} --timeout 60 --daemon \
         --pid '$DATA_DIR/gunicorn.pid' --access-logfile '$DATA_DIR/access.log' --error-logfile '$DATA_DIR/error.log'"
      ;;
    innovative-crm:stop) pkill -f 'gunicorn config.wsgi' 2>/dev/null || true ;;
    caddy:start|caddy:restart|caddy:reload) caddy stop >/dev/null 2>&1 || true; caddy start --config /etc/caddy/Caddyfile >/dev/null ;;
    *:enable|*:disable) : ;;
    *) die "svc: unsupported $name $action without systemd" ;;
  esac
}

pg_version() { ls /usr/lib/postgresql | sort -n | tail -1; }

wait_healthy() {
  local tries=${1:-30}
  for _ in $(seq 1 "$tries"); do
    if curl -fsS -H "Host: localhost" http://127.0.0.1:8001/healthz 2>/dev/null | grep -q '^ok$'; then
      return 0
    fi
    sleep 1
  done
  return 1
}

bundle_version() {  # innovative-ai-crm-1.2.3.tar.gz -> 1.2.3
  basename "$1" | sed -E 's/^innovative-ai-crm-([0-9]+\.[0-9]+\.[0-9]+)\.tar\.gz$/\1/'
}

verify_bundle() {
  local bundle=$1 sums
  sums="$(dirname "$bundle")/SHA256SUMS"
  [[ -f "$bundle" ]] || die "Bundle not found: $bundle"
  [[ -f "$sums" ]] || die "SHA256SUMS not found next to the bundle."
  (cd "$(dirname "$bundle")" && grep " $(basename "$bundle")\$" SHA256SUMS | sha256sum -c --quiet -) \
    || die "Checksum verification FAILED for $bundle — do not install it."
  log "Checksum OK: $(basename "$bundle")"
}

# Unpack a bundle into releases/<version> and build its virtualenv from the bundled wheels only.
stage_release() {
  local bundle=$1 version dest
  version=$(bundle_version "$bundle")
  [[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "Unexpected bundle file name: $(basename "$bundle")"
  dest="$RELEASES/$version"
  [[ -e "$dest" ]] && die "Release $version is already installed at $dest."
  install -d -m 0755 "$RELEASES"
  tar --no-same-owner -xzf "$bundle" -C "$RELEASES"
  mv "$RELEASES/innovative-ai-crm-$version" "$dest"
  "$PY" -m venv "$dest/.venv"
  # --no-index: never contact PyPI; --require-hashes: every wheel must match the locked hash.
  "$dest/.venv/bin/pip" install --quiet --no-index --find-links "$dest/wheels" --require-hashes -r "$dest/requirements.txt"
  chown -R root:"$APP_USER" "$dest"
  chmod -R u=rwX,g=rX,o= "$dest"
  chmod 0755 "$dest"
  echo "$dest"
}

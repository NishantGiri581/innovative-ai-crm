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
# Static files live outside DATA_DIR (which is private to the app user) so Caddy's own user can read them.
# Each release gets its own folder (STATIC_BASE/<version>, matching config/settings/prod.py) and `current`
# points at the active one, so a rollback never serves one release's templates with another's manifest.
STATIC_BASE=/var/lib/innovative-crm-static
STATIC_CURRENT="$STATIC_BASE/current"
INSTALLED_MARKER="$CONF_DIR/installed"
APP_USER=crm
DB_NAME=innovative_crm
PY=${CRM_PYTHON:-python3.12}

log() { printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*"; }
die() { log "ERROR: $*" >&2; exit 1; }
need_root() { [[ $EUID -eq 0 ]] || die "Run as root (sudo)."; }

has_systemd() { [[ -d /run/systemd/system ]]; }

# One backup/restore/upgrade/install at a time. Child scripts (e.g. the backup inside an upgrade) inherit
# the held lock. The daily backup timer waits instead of colliding with an upgrade.
ops_lock() {
  [[ -n "${CRM_OPS_LOCK_HELD:-}" ]] && return 0
  exec 9>/run/innovative-crm-ops.lock
  if ! flock -n 9; then
    log "Another backup/restore/upgrade is running; waiting for it to finish (up to 1 hour)..."
    flock -w 3600 9 || die "Timed out waiting for the other operation."
  fi
  export CRM_OPS_LOCK_HELD=1
}

# Replace a symlink in one step (rename is atomic; `ln -sfn` alone is unlink + create).
switch_link() {  # target link
  ln -sfn "$1" "$2.tmp" && mv -T "$2.tmp" "$2"
}

# Point `current` (code) and the static `current` at a release directory.
activate_release() {  # release-dir
  switch_link "$1" "$CURRENT"
  switch_link "$STATIC_BASE/$(basename "$1")" "$STATIC_CURRENT"
}

install_units() {  # release-dir
  has_systemd || return 0
  install -m 0644 "$1"/ops/systemd/innovative-crm*.service "$1"/ops/systemd/innovative-crm*.timer /etc/systemd/system/
  systemctl daemon-reload
}

# End every other session on a database (needed before renaming it during a live restore).
terminate_db_sessions() {  # db
  sudo -u postgres psql -qtAc \
    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname='$1' AND pid<>pg_backend_pid()" >/dev/null
}

version_gt() {  # a b → true if a > b (dotted versions)
  [[ "$1" != "$2" && "$(printf '%s\n%s\n' "$1" "$2" | sort -V | tail -1)" == "$1" ]]
}

# Run a Django management command as the app user with the production environment.
manage() {
  local release=${MANAGE_RELEASE:-$CURRENT}
  local run="set -a; source '$ENV_FILE'; set +a; cd '$release' && exec .venv/bin/python manage.py \"\$@\""
  if [[ -n "${CRM_OWNER_PASSWORD:-}" ]]; then
    # Scripted first setup: the password goes in on stdin, never on a command line (ps, sudo's log).
    sudo -u "$APP_USER" env -i PATH=/usr/bin:/bin HOME="$DATA_DIR" \
      bash -c "IFS= read -r CRM_OWNER_PASSWORD; export CRM_OWNER_PASSWORD; $run </dev/null" _ "$@" \
      <<<"$CRM_OWNER_PASSWORD"
  else
    sudo -u "$APP_USER" env -i PATH=/usr/bin:/bin HOME="$DATA_DIR" bash -c "$run" _ "$@"
  fi
}

# Service control. Uses systemd on a real server; falls back to direct process control in
# containers without systemd (used only by the automated install test in ops/test/).
svc() {
  local action=$1 name=$2
  if has_systemd; then
    systemctl "$action" "$name"
    return
  fi
  # Daemons started here must not inherit the ops lock (fd 9), or they would hold it forever.
  svc_direct "$action" "$name" 9>&-
}

svc_direct() {
  local action=$1 name=$2
  case "$name:$action" in
    postgresql:start|postgresql:restart) pg_ctlcluster "$(pg_version)" main start || true ;;
    postgresql:stop) pg_ctlcluster "$(pg_version)" main stop || true ;;
    innovative-crm:start|innovative-crm:restart)
      stop_gunicorn
      sudo -u "$APP_USER" env -i PATH=/usr/bin:/bin HOME="$DATA_DIR" bash -c \
        "set -a; source '$ENV_FILE'; set +a; cd '$CURRENT' && exec .venv/bin/gunicorn config.wsgi:application \
         --bind 127.0.0.1:8001 --workers \${GUNICORN_WORKERS:-2} --timeout 60 --daemon \
         --pid '$DATA_DIR/gunicorn.pid' --error-logfile '$DATA_DIR/error.log'"
      ;;
    innovative-crm:stop) stop_gunicorn ;;
    caddy:start|caddy:restart|caddy:reload) caddy stop >/dev/null 2>&1 || true; caddy start --config /etc/caddy/Caddyfile >/dev/null ;;
    *:enable|*:disable) : ;;
    *) die "svc: unsupported $name $action without systemd" ;;
  esac
}

# Container fallback only: stop Gunicorn and wait until it has really exited (it releases port 8001 only at the
# end of its graceful shutdown; starting the next one earlier makes it fail to bind).
stop_gunicorn() {
  pkill -f 'gunicorn config.wsgi' 2>/dev/null || true
  for _ in $(seq 1 40); do
    pgrep -f 'gunicorn config.wsgi' >/dev/null || return 0   # (zombies have no command line: not matched)
    sleep 0.5
  done
  pkill -9 -f 'gunicorn config.wsgi' 2>/dev/null || true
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
  (cd "$(dirname "$bundle")" && awk -v f="$(basename "$bundle")" '$2 == f' SHA256SUMS | grep . | sha256sum -c --quiet -) \
    || die "Checksum verification FAILED for $bundle — do not install it."
  log "Checksum OK: $(basename "$bundle")"
}

# Unpack a bundle into releases/<version> and build its virtualenv from the bundled wheels only.
# A leftover folder from an earlier failed attempt (never the running release) is replaced, so a failed
# install or upgrade can simply be re-run.
stage_release() {
  local bundle=$1 version dest stage
  version=$(bundle_version "$bundle")
  [[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "Unexpected bundle file name: $(basename "$bundle")"
  dest="$RELEASES/$version"; stage="$RELEASES/.unpack-$version"
  [[ "$(readlink -f "$CURRENT" 2>/dev/null)" == "$dest" ]] && die "Release $version is the running release."
  install -d -m 0755 "$RELEASES"
  if [[ -e "$dest" ]]; then log "Replacing unused release folder $dest (earlier attempt)" >&2; rm -rf "$dest"; fi
  rm -rf "$stage"; mkdir -m 0700 "$stage"
  tar --no-same-owner -xzf "$bundle" -C "$stage"
  local bundle_arch
  bundle_arch=$(cat "$stage/innovative-ai-crm-$version/ARCH" 2>/dev/null || echo x86_64)
  if [[ "$bundle_arch" != "$(uname -m)" ]]; then
    rm -rf "$stage"
    die "This bundle was built for $bundle_arch, but this server is $(uname -m). Use the matching bundle."
  fi
  mv "$stage/innovative-ai-crm-$version" "$dest"; rmdir "$stage"
  "$PY" -m venv "$dest/.venv"
  # --no-index: never contact PyPI; --require-hashes: every wheel must match the locked hash.
  "$dest/.venv/bin/pip" install --quiet --no-index --find-links "$dest/wheels" --require-hashes -r "$dest/requirements.txt"
  chown -R root:"$APP_USER" "$dest"
  chmod -R u=rwX,g=rX,o= "$dest"
  chmod 0755 "$dest"
  # Per-release static folder, written by collectstatic (app user), readable by Caddy.
  install -d -o root -g root -m 0755 "$STATIC_BASE"
  rm -rf "${STATIC_BASE:?}/$version"
  install -d -o "$APP_USER" -g "$APP_USER" -m 0755 "$STATIC_BASE/$version"
  echo "$dest"
}

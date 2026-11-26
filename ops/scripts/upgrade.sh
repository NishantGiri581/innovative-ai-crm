#!/usr/bin/env bash
# Upgrade to a new release bundle, with a backup first and automatic rollback on failure.
#
#   sudo upgrade.sh /path/to/innovative-ai-crm-X.Y.Z.tar.gz
#
# Run it inside `tmux` (or `screen`) so a dropped SSH session cannot interrupt it.
# Steps: verify checksum → stage release offline (app still running) → stop app → encrypted backup →
# migrate → collectstatic → switch `current` → start → health + smoke check.
# The backup is taken after the stop, so nothing staff save can be lost by a rollback.
# On any failure or interruption after the stop: switch back to the previous release (code, static files,
# systemd units) and, if migrations may have run, restore the pre-upgrade backup into the live database.
set -Eeuo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
source "$HERE/lib.sh"
need_root
BUNDLE=${1:?usage: upgrade.sh BUNDLE.tar.gz}
[[ -f "$INSTALLED_MARKER" && -L "$CURRENT" ]] || die "No completed installation found. Use install.sh."
ops_lock
PREVIOUS=$(readlink -f "$CURRENT")
NEW_VERSION=$(bundle_version "$BUNDLE")
OLD_VERSION=$(basename "$PREVIOUS")
log "Upgrade $OLD_VERSION → $NEW_VERSION"
[[ "$NEW_VERSION" != "$OLD_VERSION" ]] || die "Version $NEW_VERSION is already the current release."
version_gt "$NEW_VERSION" "$OLD_VERSION" \
  || die "$NEW_VERSION is older than the running $OLD_VERSION: downgrades are not supported (restore a backup instead)."

verify_bundle "$BUNDLE"

NEW=$(stage_release "$BUNDLE")
log "Staged $NEW"
log "Pending migrations:"
MANAGE_RELEASE="$NEW" manage showmigrations --plan | grep -F '[ ]' || log "(none)"

MIGRATED=0; BACKUP=""
rollback() {
  trap - ERR INT TERM HUP
  # The trap can fire inside `MANAGE_RELEASE="$NEW" manage ...`, where that variable is still exported:
  # drop it, or the restore below would migrate with the NEW (failed) release's code.
  unset MANAGE_RELEASE
  log "ROLLING BACK to $OLD_VERSION"
  svc stop innovative-crm || true
  activate_release "$PREVIOUS"
  install_units "$PREVIOUS" || true
  if [[ $MIGRATED -eq 1 ]]; then
    log "Restoring the pre-upgrade backup $BACKUP"
    "$PREVIOUS/ops/scripts/restore.sh" "$BACKUP" --into-live --no-safety-backup || {
      log "AUTOMATIC RESTORE FAILED. Manual recovery: see docs/installation.md → 'Upgrade recovery'."
      exit 2
    }
  else
    svc start innovative-crm
  fi
  if wait_healthy 30; then log "Rolled back; $OLD_VERSION is running again."; else log "Rollback done but health check failed."; fi
  exit 1
}
trap rollback ERR INT TERM HUP

svc stop innovative-crm
has_systemd && systemctl stop innovative-crm-maintenance.service 2>/dev/null || true
log "Pre-upgrade backup (required; the CRM is stopped, so it holds every saved change)"
BACKUP=$("$HERE/backup.sh" | tail -1)
[[ -f "$BACKUP" ]] || { log "Backup failed — nothing was changed."; false; }
MIGRATED=1
MANAGE_RELEASE="$NEW" manage migrate --noinput
MANAGE_RELEASE="$NEW" manage collectstatic --noinput >/dev/null
MANAGE_RELEASE="$NEW" manage check --deploy --fail-level ERROR
activate_release "$NEW"
install_units "$NEW"
svc start innovative-crm
wait_healthy 40 || false
"$NEW/ops/scripts/smoke_check.sh" || false
trap - ERR INT TERM HUP
log "Upgrade to $NEW_VERSION done. Pre-upgrade backup: $BACKUP"
log "Old release kept at $PREVIOUS (remove after a few days with: rm -rf $PREVIOUS $STATIC_BASE/$OLD_VERSION)."

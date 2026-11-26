#!/usr/bin/env bash
# Upgrade to a new release bundle, with a backup first and automatic rollback on failure.
#
#   sudo upgrade.sh /path/to/innovative-ai-crm-X.Y.Z.tar.gz
#
# Steps: verify checksum → encrypted backup → stage release offline → stop app → migrate →
# collectstatic → switch `current` → start → health + smoke check.
# On any failure after the stop: switch back to the previous release and, if migrations ran,
# restore the pre-upgrade backup into the live database. Recovery is printed if that also fails.
set -Eeuo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
source "$HERE/lib.sh"
need_root
BUNDLE=${1:?usage: upgrade.sh BUNDLE.tar.gz}
[[ -L "$CURRENT" ]] || die "No installed release found. Use install.sh."
PREVIOUS=$(readlink -f "$CURRENT")
NEW_VERSION=$(bundle_version "$BUNDLE")
OLD_VERSION=$(basename "$PREVIOUS")
log "Upgrade $OLD_VERSION → $NEW_VERSION"
[[ "$NEW_VERSION" != "$OLD_VERSION" ]] || die "Version $NEW_VERSION is already the current release."

verify_bundle "$BUNDLE"

log "Pre-upgrade backup (required)"
BACKUP=$("$HERE/backup.sh" | tail -1)
[[ -f "$BACKUP" ]] || die "Backup failed — upgrade aborted, nothing changed."

NEW=$(stage_release "$BUNDLE" | tail -1)
log "Staged $NEW"
log "Pending migrations:"
MANAGE_RELEASE="$NEW" manage showmigrations --plan | grep -F '[ ]' || log "(none)"

MIGRATED=0
rollback() {
  log "ROLLING BACK to $OLD_VERSION"
  svc stop innovative-crm || true
  ln -sfn "$PREVIOUS" "$CURRENT"
  if [[ $MIGRATED -eq 1 ]]; then
    log "Restoring the pre-upgrade backup $BACKUP"
    "$PREVIOUS/ops/scripts/restore.sh" "$BACKUP" --into-live || {
      log "AUTOMATIC RESTORE FAILED. Manual recovery: see docs/installation.md → 'Upgrade recovery'."
      exit 2
    }
  else
    svc start innovative-crm
  fi
  wait_healthy 30 && log "Rolled back; $OLD_VERSION is running again." || log "Rollback started but health check failed."
  exit 1
}
trap rollback ERR

svc stop innovative-crm
MIGRATED=1
MANAGE_RELEASE="$NEW" manage migrate --noinput
MANAGE_RELEASE="$NEW" manage collectstatic --noinput >/dev/null
MANAGE_RELEASE="$NEW" manage check --deploy --fail-level ERROR
ln -sfn "$NEW" "$CURRENT"
if has_systemd; then
  install -m 0644 "$NEW"/ops/systemd/innovative-crm*.service "$NEW"/ops/systemd/innovative-crm*.timer /etc/systemd/system/
  systemctl daemon-reload
fi
svc start innovative-crm
wait_healthy 40 || false
"$NEW/ops/scripts/smoke_check.sh" || false
trap - ERR
log "Upgrade to $NEW_VERSION done. Pre-upgrade backup: $BACKUP"
log "Old release kept at $PREVIOUS (remove after a few days with: rm -rf $PREVIOUS)."

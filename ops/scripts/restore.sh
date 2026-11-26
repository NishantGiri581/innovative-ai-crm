#!/usr/bin/env bash
# Restore an encrypted backup.
#
#   sudo restore.sh BACKUP.tar.gpg --verify          # restore into a scratch database, check it, drop it
#   sudo restore.sh BACKUP.tar.gpg --into-live       # replace the live database (stops the CRM first)
#
# Options: --passphrase-file FILE (default: from backup.env), --keep-scratch (do not drop the test DB),
#          --no-safety-backup (used by upgrade rollback, which already has its pre-upgrade backup).
# Recommended monthly: run --verify on the latest backup, and once a year restore on a spare machine.
set -Eeuo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
source "$HERE/lib.sh"
need_root
ops_lock
unset MANAGE_RELEASE   # always the installed release (`current`), never one inherited from a caller

FILE=""; MODE=""; PASS=""; KEEP=0; SAFETY=1
while [[ $# -gt 0 ]]; do
  case "$1" in
    --verify) MODE=verify; shift ;;
    --into-live) MODE=live; shift ;;
    --passphrase-file) PASS="$2"; shift 2 ;;
    --keep-scratch) KEEP=1; shift ;;
    --no-safety-backup) SAFETY=0; shift ;;
    *) FILE="$1"; shift ;;
  esac
done
[[ -n "$FILE" && -n "$MODE" ]] || die "Usage: restore.sh BACKUP.tar.gpg --verify|--into-live"
if [[ -z "$PASS" && -f "$BACKUP_CONF" ]]; then
  # shellcheck disable=SC1090
  source "$BACKUP_CONF"; PASS=$BACKUP_PASSPHRASE_FILE
fi
[[ -r "$PASS" ]] || die "Give --passphrase-file (the backup passphrase)."
if [[ -f "$FILE.sha256" ]]; then
  (cd "$(dirname "$FILE")" && sha256sum -c --quiet "$(basename "$FILE").sha256") || die "Backup checksum mismatch."
  log "Backup checksum OK"
fi

WORK=$(mktemp -d); trap 'rm -rf "$WORK"' EXIT; chmod 0700 "$WORK"
gpg --batch --quiet --pinentry-mode loopback --passphrase-file "$PASS" --decrypt "$FILE" | tar -C "$WORK" -xf - \
  || die "Could not decrypt the backup (wrong passphrase or damaged file)."
BACKUP_VERSION=$(cat "$WORK/VERSION")
INSTALLED_VERSION=$(basename "$(readlink -f "$CURRENT")")
log "Backup from release $BACKUP_VERSION (installed: $INSTALLED_VERSION)"
if version_gt "$BACKUP_VERSION" "$INSTALLED_VERSION"; then
  if [[ "$MODE" == live ]]; then
    die "This backup is from release $BACKUP_VERSION, newer than the installed $INSTALLED_VERSION. Install $BACKUP_VERSION first."
  fi
  log "WARNING: this backup is from a newer release; install $BACKUP_VERSION before restoring it live."
fi

count_rows() {  # $1 = database
  sudo -u postgres psql -d "$1" -tAc \
    "SELECT (SELECT count(*) FROM customers_customer)||' customers, '||(SELECT count(*) FROM leads_lead)||' enquiries, '||(SELECT count(*) FROM sales_deal)||' sales, '||(SELECT count(*) FROM sales_payment)||' payments'"
}

if [[ "$MODE" == verify ]]; then
  SCRATCH="${DB_NAME}_restore_check"
  sudo -u postgres dropdb --if-exists "$SCRATCH"
  sudo -u postgres createdb -O "$APP_USER" "$SCRATCH"
  # Root reads the dump and streams it, so the decrypted data never has to be readable by another user.
  sudo -u postgres pg_restore --no-owner --role="$APP_USER" --exit-on-error -d "$SCRATCH" < "$WORK/database.dump"
  log "Restored into $SCRATCH: $(count_rows "$SCRATCH")"
  [[ $KEEP -eq 1 ]] || sudo -u postgres dropdb "$SCRATCH"
  log "Verify OK"
  exit 0
fi

if [[ $SAFETY -eq 1 ]]; then
  log "Taking a safety backup of the current database first"
  "$HERE/backup.sh" >/dev/null || die "Safety backup failed; nothing was changed. Fix backups first (or see docs)."
fi
svc stop innovative-crm
has_systemd && systemctl stop innovative-crm-maintenance.service innovative-crm-backup.service 2>/dev/null || true

MOVED=0
live_failed() {
  trap - ERR INT TERM HUP
  log "Restore failed — putting the previous database back"
  if [[ $MOVED -eq 1 ]]; then
    terminate_db_sessions "$DB_NAME" || true
    sudo -u postgres dropdb --if-exists "$DB_NAME" || true
    sudo -u postgres psql -qc "ALTER DATABASE ${DB_NAME}_previous RENAME TO $DB_NAME" || true
  fi
  svc start innovative-crm || true
  die "Restore failed; the previous database is back in place and the CRM was started again."
}
trap live_failed ERR INT TERM HUP
sudo -u postgres dropdb --if-exists "${DB_NAME}_previous"
terminate_db_sessions "$DB_NAME"   # a rename needs no one connected (admin psql, a running timer job)
sudo -u postgres psql -qc "ALTER DATABASE $DB_NAME RENAME TO ${DB_NAME}_previous"
MOVED=1
sudo -u postgres createdb -O "$APP_USER" "$DB_NAME"
# Root reads the dump and streams it, so the decrypted data never has to be readable by another user.
sudo -u postgres pg_restore --no-owner --role="$APP_USER" --exit-on-error -d "$DB_NAME" < "$WORK/database.dump"
# A backup from an older release is brought up to the installed version.
manage migrate --noinput
trap - ERR INT TERM HUP
svc start innovative-crm
wait_healthy 30 || die "CRM not healthy after restore. Previous DB kept as ${DB_NAME}_previous."
log "Live restore done: $(count_rows "$DB_NAME"). Previous database kept as ${DB_NAME}_previous (drop it when satisfied)."

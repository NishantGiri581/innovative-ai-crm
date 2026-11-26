#!/usr/bin/env bash
# Encrypted backup of the CRM database and configuration.
#
#   sudo backup.sh --init /mnt/crm-backups   # one-time: backup folder (separate disk/NAS) + passphrase file
#   sudo backup.sh               # take a backup now (the systemd timer runs this daily)
#
# Output in BACKUP_DIR (point it at a separate, customer-controlled disk/NAS mount):
#   crm-YYYYmmdd-HHMMSS.tar.gpg  (AES-256, symmetric, passphrase from BACKUP_PASSPHRASE_FILE)
#   crm-YYYYmmdd-HHMMSS.tar.gpg.sha256
# The archive contains: database.dump (pg_dump custom format), crm.env, VERSION.
# KEEP THE PASSPHRASE OFFLINE AS WELL (printed / in the owner's safe): without it backups cannot be read.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
source "$HERE/lib.sh"
need_root
ops_lock

if [[ "${1:-}" == "--init" ]]; then
  DIR=${2:?Give the backup folder, on a separate disk or NAS mount, e.g. backup.sh --init /mnt/crm-backups}
  install -d -m 0700 "$DIR"
  PASS="$CONF_DIR/backup.passphrase"
  if [[ ! -f "$PASS" ]]; then
    ( umask 077; "$PY" -c 'import secrets; print(secrets.token_urlsafe(32))' > "$PASS" )
  fi
  chmod 0400 "$PASS"
  cat > "$BACKUP_CONF" <<CONF
BACKUP_DIR=$DIR
BACKUP_PASSPHRASE_FILE=$PASS
BACKUP_KEEP_DAYS=30
CONF
  chmod 0600 "$BACKUP_CONF"
  has_systemd && systemctl enable --now innovative-crm-backup.timer || true
  log "Backups configured in $DIR. Write down the passphrase stored in $PASS and keep it offline."
  exit 0
fi

[[ -f "$BACKUP_CONF" ]] || die "Run 'backup.sh --init' first."
# shellcheck disable=SC1090
source "$BACKUP_CONF"
[[ -r "$BACKUP_PASSPHRASE_FILE" ]] || die "Passphrase file missing: $BACKUP_PASSPHRASE_FILE"
install -d -m 0700 "$BACKUP_DIR"

STAMP=$(date +%Y%m%d-%H%M%S)
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
chmod 0700 "$WORK"

log "Dumping database $DB_NAME"
sudo -u postgres pg_dump --format=custom --no-owner "$DB_NAME" > "$WORK/database.dump"
cp "$ENV_FILE" "$WORK/crm.env"
basename "$(readlink -f "$CURRENT")" > "$WORK/VERSION"

OUT="$BACKUP_DIR/crm-$STAMP.tar.gpg"
# Written under a temporary name and renamed when complete: a failed run never leaves a "backup" behind.
trap 'rm -rf "$WORK"; rm -f "$OUT.part"' EXIT
( umask 077
  tar -C "$WORK" -cf - database.dump crm.env VERSION \
    | gpg --batch --yes --quiet --pinentry-mode loopback --passphrase-file "$BACKUP_PASSPHRASE_FILE" \
          --symmetric --cipher-algo AES256 --output "$OUT.part" )
mv "$OUT.part" "$OUT"
(cd "$BACKUP_DIR" && sha256sum "$(basename "$OUT")" > "$(basename "$OUT").sha256")

find "$BACKUP_DIR" -maxdepth 1 -name 'crm-*.tar.gpg*' -mtime +"${BACKUP_KEEP_DAYS:-30}" -delete
log "Backup written: $OUT ($(du -h "$OUT" | cut -f1))"
echo "$OUT"

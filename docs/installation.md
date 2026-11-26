# Installation and operations — Innovative Ai CRM

Audience: the person who installs and maintains the CRM server at a customer's office.

## 1. What you need

### Supported versions (v1)

| Component | Supported | Notes |
|---|---|---|
| Server OS | **Ubuntu 24.04 LTS (x86_64)** | The only officially supported server OS in v1 |
| Python | 3.12 (Ubuntu package `python3.12`) | |
| PostgreSQL | 16 (Ubuntu package `postgresql-16`) | Local only; never exposed to the network |
| Web server | Caddy 2 (Ubuntu package `caddy`) | HTTPS with its own local certificate authority |
| Staff devices | Any current Chrome, Edge, Firefox or Safari on Windows, macOS, Linux, Android, iOS | Same office LAN |

### Hardware (starting point — confirm with the phase 8 load test)

| Office size | CPU | RAM | Disk |
|---|---|---|---|
| Up to 25 staff | 2 cores | 4 GB | 64 GB SSD |
| 25–150 staff | 4 cores | 8 GB | 128 GB SSD |
| 150+ staff / 1,000 concurrent target | 8 cores | 16 GB | 256 GB SSD (measure first — see `docs/performance.md`) |

Storage grows slowly (roughly 5–10 KB per customer with history). Keep at least 20% free.

### Electricity, network and maintenance

- Put the server and the office switch/router on a **UPS** (at least 15 minutes) so power cuts do not
  corrupt the database. Typical small server: 30–60 W continuous (≈ 25–45 kWh/month).
- Give the server a **fixed LAN IP** (DHCP reservation) and, if possible, a local DNS name such as
  `crm.office.lan` on the router.
- Backups must go to **separate, customer-controlled storage** (USB disk rotated off-site, or a NAS).
- Maintenance: check the backup report weekly, run `restore.sh --verify` monthly, apply Ubuntu security
  updates monthly (needs internet or an offline update source), and plan CRM upgrades with the steps in §6.

## 2. OS prerequisites (internet needed once, during server preparation)

```bash
sudo apt update
sudo apt install -y python3.12 python3.12-venv postgresql-16 caddy gnupg curl ca-certificates sudo tzdata
sudo timedatectl set-timezone Asia/Kolkata
```

That is everything. The CRM itself installs **without internet** from the release bundle.

## 3. Install from the offline release bundle

Copy `innovative-ai-crm-X.Y.Z.tar.gz` **and** `SHA256SUMS` to the server (USB stick is fine), then:

```bash
cd /path/to/bundle
tar -xzf innovative-ai-crm-X.Y.Z.tar.gz
sudo ./innovative-ai-crm-X.Y.Z/ops/scripts/install.sh innovative-ai-crm-X.Y.Z.tar.gz \
     --hostname crm.office.lan --ip 192.168.1.20
```

The installer:

1. Verifies the bundle checksum (refuses a damaged or altered bundle).
2. Creates the system user `crm`, folders `/opt/innovative-crm`, `/etc/innovative-crm`, `/var/lib/innovative-crm`.
3. Creates the PostgreSQL role and database (local socket, peer authentication — no password, no network port).
4. Writes `/etc/innovative-crm/crm.env` (random secret key, allowed host names, mode 0640). This file is
   the app configuration; it is included (encrypted) in every backup.
5. Installs the Python packages **only from the bundled wheels** (`pip --no-index --require-hashes`).
6. Runs migrations, collects static files, runs Django's deployment checks.
7. Configures Caddy (HTTPS for the given names/IP) and the systemd services; waits for `/healthz`.

Then create the business and the first owner, and set up backups:

```bash
sudo /opt/innovative-crm/current/ops/scripts/manage.sh setup_business \
     --business "Your Business" --owner owner --vertical showroom   # or travel, coaching, agency
sudo /opt/innovative-crm/current/ops/scripts/backup.sh --init /mnt/crm-backups
```

### What listens on the network

| Port | Process | Reachable from |
|---|---|---|
| 443 (and 80 → redirect) | Caddy | Office LAN |
| 8001 | Gunicorn | **localhost only** |
| 5432 | PostgreSQL | **localhost only** (Ubuntu default `listen_addresses = 'localhost'`) |
| 2019 | Caddy admin API | **localhost only** |

Optional: `sudo ufw allow 443/tcp && sudo ufw allow 80/tcp && sudo ufw allow OpenSSH && sudo ufw enable`.

## 4. LAN HTTPS: trust the local certificate on each device (once)

Caddy creates its own certificate authority on the server (`tls internal`); no public CA and no internet
are involved. Each staff device must trust its **root certificate** once, otherwise browsers show a warning.

```bash
# on the server: copy the root certificate somewhere you can fetch it (USB or a shared folder)
sudo cp /var/lib/caddy/.local/share/caddy/pki/authorities/local/root.crt ~/innovative-crm-root.crt
```

| Device | How to trust `innovative-crm-root.crt` |
|---|---|
| Windows | Double-click → Install Certificate → Local Machine → "Trusted Root Certification Authorities" |
| macOS | Open in Keychain Access → System keychain → double-click the certificate → Trust → "Always Trust" |
| Android | Settings → Security → Encryption & credentials → Install a certificate → CA certificate |
| iPhone/iPad | AirDrop/e-mail the file → install profile → Settings → General → About → Certificate Trust Settings → enable |
| Linux (Chrome/Firefox) | `sudo cp root.crt /usr/local/share/ca-certificates/innovative-crm.crt && sudo update-ca-certificates`; Firefox: Settings → Certificates → Import |

Only install this certificate on office devices. HSTS is **off** by default (a broken trust would otherwise
lock browsers out); enable it with `DJANGO_SECURE_HSTS_SECONDS=31536000` in `crm.env` once every device trusts the CA.

## 5. Backups and restore

- `backup.sh` (daily via `innovative-crm-backup.timer` at 22:30) writes `crm-YYYYmmdd-HHMMSS.tar.gpg` +
  `.sha256` to `BACKUP_DIR`. Contents: PostgreSQL dump (custom format), `crm.env`, release version.
  Encryption: GnuPG symmetric **AES-256** with the passphrase in `/etc/innovative-crm/backup.passphrase`.
  Backups older than `BACKUP_KEEP_DAYS` (30) are removed from that folder.
- **Write the passphrase down and keep it offline** (owner's safe). Without it no backup can be restored.
- What must be recovered after a server loss: the database (in the backup), `crm.env` (in the backup — it
  contains the secret key and host names), and the release bundle of the same or newer version.
  There are no other data files in v1 (no uploads are stored; CSV imports are written into the database).

```bash
sudo /opt/innovative-crm/current/ops/scripts/restore.sh /mnt/crm-backups/crm-...tar.gpg --verify      # monthly check
sudo /opt/innovative-crm/current/ops/scripts/restore.sh /mnt/crm-backups/crm-...tar.gpg --into-live   # real restore
```

`--verify` restores into a scratch database, prints row counts and drops it. `--into-live` first takes a
safety backup, stops the CRM, keeps the current database as `innovative_crm_previous`, restores, migrates
to the installed version, starts the CRM and checks health. If the restore fails, the previous database is
put back automatically.

**Restore on a new server:** install the OS prerequisites, run `install.sh` with the same host names,
copy the passphrase file, then `restore.sh BACKUP --into-live --passphrase-file /path/to/passphrase`, and
copy `crm.env` from the backup if you want to keep the old secret key (otherwise users simply log in again).

## 6. Upgrades

Upgrades are manual and approved per customer. Copy the new bundle and its `SHA256SUMS`, then:

```bash
sudo /opt/innovative-crm/current/ops/scripts/upgrade.sh /path/innovative-ai-crm-X.Y.Z.tar.gz
```

The script verifies the checksum, **takes an encrypted backup (mandatory)**, installs the new release next
to the old one (offline), shows pending migrations, stops the CRM, migrates, collects static files, switches
`/opt/innovative-crm/current`, starts it and runs the health and smoke checks.

**If anything fails after the CRM was stopped, it rolls back automatically:** `current` goes back to the old
release and, if migrations had started, the pre-upgrade backup is restored into the live database.

### Upgrade recovery (if the automatic rollback also fails)

1. `sudo systemctl stop innovative-crm`
2. `sudo ln -sfn /opt/innovative-crm/releases/<OLD_VERSION> /opt/innovative-crm/current`
3. `sudo /opt/innovative-crm/releases/<OLD_VERSION>/ops/scripts/restore.sh <pre-upgrade backup> --into-live`
   (the path is printed at the start of the upgrade; backups are in `BACKUP_DIR`)
4. `sudo systemctl start innovative-crm` and open `https://<host>/healthz` → `ok`
5. Keep the failed release folder and the upgrade log for the vendor.

## 7. Day-to-day commands

| Task | Command |
|---|---|
| Status / logs | `systemctl status innovative-crm` · `journalctl -u innovative-crm -n 200` |
| Restart | `sudo systemctl restart innovative-crm` |
| Health | `curl -s http://127.0.0.1:8001/healthz` |
| Owner lost password | `sudo .../ops/scripts/manage.sh reset_owner_password owner` |
| Smoke check | `sudo .../ops/scripts/smoke_check.sh https://crm.office.lan` |

Daily maintenance (`innovative-crm-maintenance.timer`, 03:15) removes old failed-login records, stale CSV
import previews (7 days) and expired sessions.

## 8. Verified

The full sequence above (offline install, HTTPS via the local CA, login, localhost-only ports, encrypted
backup, restore verify + live restore, upgrade, automatic rollback of a failing upgrade, systemd unit
validation) is exercised by `ops/test/run_docker_test.sh` in an Ubuntu 24.04 amd64 container started with
`--network none`. The systemd services themselves (start/stop under systemd, unit hardening) and a real
LAN with client devices still need to be checked on a physical or VM server — see `Ai.md` for status.

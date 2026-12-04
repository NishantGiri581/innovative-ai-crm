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
- Maintenance: check weekly that new backups appear (`ls -lt /mnt/crm-backups | head`,
  `systemctl status innovative-crm-backup` — a failed run shows as "failed"), run `restore.sh --verify` monthly, apply Ubuntu security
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
2. Creates the system user `crm`, folders `/opt/innovative-crm`, `/etc/innovative-crm`, `/var/lib/innovative-crm`
   (private to `crm`) and `/var/lib/innovative-crm-static` (CSS/JS, one folder per release, readable by Caddy).
3. Creates the PostgreSQL role and database (local socket, peer authentication — no password, no network port).
4. Writes `/etc/innovative-crm/crm.env` (random secret key, allowed host names, mode 0640). This file is
   the app configuration; it is included (encrypted) in every backup.
5. Installs the Python packages **only from the bundled wheels** (`pip --no-index --require-hashes`).
6. Runs migrations, collects static files, runs Django's deployment checks.
7. Configures Caddy (HTTPS for the given names/IP; an existing `/etc/caddy/Caddyfile` is saved as
   `Caddyfile.before-crm-*`) and the systemd services; waits for `/healthz` and runs the smoke check.

If the script stops with an error, fix the cause and run the same command again: it continues an unfinished
install. Once an install has completed it refuses to run again (use `upgrade.sh`).

Then create the business and the first owner, and set up backups:

```bash
sudo /opt/innovative-crm/current/ops/scripts/manage.sh setup_business \
     --business "Your Business" --owner owner --vertical travel
sudo /opt/innovative-crm/current/ops/scripts/backup.sh --init /mnt/crm-backups   # a separate disk/NAS mount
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
safety backup (and stops if that fails), stops the CRM and the maintenance/backup jobs, disconnects any other
database sessions, keeps the current database as `innovative_crm_previous`, restores, migrates to the
installed version, starts the CRM and checks health. If any step fails or is interrupted, the previous
database is put back and the CRM started again. A backup from a **newer** release than the installed one is
refused: install that release first. Backup, restore and upgrade never run at the same time (the daily
backup waits for a running upgrade).

**Restore on a new server:** install the OS prerequisites, run `install.sh` with the same host names,
copy the passphrase file, then `restore.sh BACKUP --into-live --passphrase-file /path/to/passphrase`.
To keep the old secret key (otherwise users simply log in again), take `crm.env` out of the backup and put it
in place of the new one:

```bash
sudo sh -c 'umask 077; gpg --batch --pinentry-mode loopback --passphrase-file /path/to/passphrase \
  --decrypt BACKUP.tar.gpg | tar -xOf - crm.env > /etc/innovative-crm/crm.env'
sudo chown root:crm /etc/innovative-crm/crm.env && sudo chmod 0640 /etc/innovative-crm/crm.env
sudo systemctl restart innovative-crm
```

Check that `DJANGO_ALLOWED_HOSTS` in that file matches the new server's names/IP.

## 6. Upgrades

Upgrades are manual and approved per customer. Copy the new bundle and its `SHA256SUMS`, then run the
**installed** release's upgrade script (it reads the new bundle) inside `tmux`, so a dropped SSH connection
cannot interrupt it:

```bash
tmux new -s upgrade
sudo /opt/innovative-crm/current/ops/scripts/upgrade.sh /path/innovative-ai-crm-X.Y.Z.tar.gz
```

The script verifies the checksum, installs the new release next to the old one (offline, CRM still running),
shows pending migrations, stops the CRM, **takes an encrypted backup (mandatory; taken after the stop so it
holds every saved change)**, migrates, collects static files into the new release's own static folder,
switches `/opt/innovative-crm/current`, starts it and runs the health and smoke checks. Older bundles are
refused (no downgrades — restore a backup instead).

**If anything fails or is interrupted (Ctrl-C) after the CRM was stopped, it rolls back automatically:**
code, static files and systemd units go back to the old release and, if migrations may have run, the
pre-upgrade backup is restored into the live database. A failed upgrade can be retried with the same command
once the cause is fixed.

After a few days, remove the old release: `sudo rm -rf /opt/innovative-crm/releases/<OLD>
/var/lib/innovative-crm-static/<OLD>` (the upgrade prints this command).

### Upgrade recovery (if the automatic rollback also fails)

1. `sudo systemctl stop innovative-crm`
2. `sudo ln -sfn /opt/innovative-crm/releases/<OLD_VERSION> /opt/innovative-crm/current` and
   `sudo ln -sfn /var/lib/innovative-crm-static/<OLD_VERSION> /var/lib/innovative-crm-static/current`
3. `sudo /opt/innovative-crm/releases/<OLD_VERSION>/ops/scripts/restore.sh <pre-upgrade backup> --into-live`
   (the path is printed at the start of the upgrade; backups are in `BACKUP_DIR`)
4. `sudo systemctl start innovative-crm` and open `https://<host>/healthz` → `ok`
5. Keep the failed release folder and the upgrade log for the vendor.

## 7. Day-to-day commands

| Task | Command |
|---|---|
| Status / logs | `systemctl status innovative-crm` · `journalctl -u innovative-crm -n 200` (errors only: there is no access log, because URLs contain search terms and phone numbers) |
| Restart | `sudo systemctl restart innovative-crm` |
| Health | `curl -s http://127.0.0.1:8001/healthz` |
| Owner lost password | `sudo .../ops/scripts/manage.sh reset_owner_password owner` |
| Smoke check | `sudo .../ops/scripts/smoke_check.sh https://crm.office.lan` |

Daily maintenance (`innovative-crm-maintenance.timer`, 03:15) removes old failed-login records, stale CSV
import previews (7 days) and expired sessions.

`innovative-crm-outbox.timer` (every 5 minutes) delivers queued integration work (see
`docs/architecture.md` → "Integrations"). It is the **only** unit in this install allowed outbound
internet — every other unit, including the app itself, denies it. With no integration provider
configured it has nothing to deliver and does nothing. Two settings control the public website
enquiry form's spam protection: `CRM_PUBLIC_INTAKE_MAX_PER_IP` (default 10) and
`CRM_PUBLIC_INTAKE_WINDOW_SECONDS` (default 600).

**WhatsApp Business (Meta Cloud API)**, once the owner has an account: set `WHATSAPP_ACCESS_TOKEN`,
`WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_APP_SECRET` and `WHATSAPP_VERIFY_TOKEN` in `crm.env` (never
anywhere else). Sending then works as soon as the outbox timer next runs. **Receiving** a
customer's WhatsApp messages needs Meta's servers to reach `https://<your-domain>/public/whatsapp/webhook/`
over the public internet with `WHATSAPP_VERIFY_TOKEN` registered in Meta's App dashboard as the
webhook's verify token — this install is LAN-only by default (§4), so that is a separate,
deliberate decision (a port opened to the office's own public IP with its own certificate, or a
small relay service) made and approved per customer, not a default of this installer.

### Phase 27 inbound enquiries

Set the automated intake branch in **Integrations ? Settings**, configure credentials for each
enabled source in the protected service environment, and keep the existing outbox timer running.
See [Phase 27 inbound leads](inbound-leads.md) for the browser form, native webhook and relay
configuration, payload contract and owner retry behavior.

### Razorpay payment links (optional; disabled by default)

The app only creates Razorpay-hosted payment links; it never receives or stores card, UPI or bank
details. The feature remains unavailable until `RAZORPAY_ENABLED=true` and all three credentials
below are present in the protected `/etc/innovative-crm/crm.env` file. Do not put credentials in
source code, `.env.example`, logs or the project journal:

```text
RAZORPAY_ENABLED=true
RAZORPAY_KEY_ID=<merchant API key id>
RAZORPAY_KEY_SECRET=<merchant API key secret>
RAZORPAY_WEBHOOK_SECRET=<webhook secret configured in Razorpay>
```

Restart the service after changing environment values. Staff can then queue a link for an active
sale, limited to its current pending balance. The outbox worker creates the link when network access
is available; staff must deliver the resulting URL through an approved customer channel.
Outstanding payment-link amounts reserve part of the sale balance so separate links cannot together
exceed it. After checking Razorpay, an owner can release a reservation only when the link is
canceled, expired or was never created; that action is audited. Uncertain API outcomes are held for
manual reconciliation rather than retried automatically.
Razorpay's signed webhook endpoint is `/public/razorpay/webhook/`. The standard install is LAN-only:
receiving provider webhooks requires a separately approved public HTTPS gateway/relay decision.
Do not expose PostgreSQL or the local application database to the internet. This implementation has
only mocked provider tests; do not enable it for real payments until sandbox and provider acceptance,
webhook reachability, timeout/retry behavior, and payment reconciliation have been verified.

## 8. Verified

The full sequence above (offline install, HTTPS via the local CA, login, localhost-only ports, encrypted
backup, restore verify + live restore, upgrade, automatic rollback of a failing upgrade, systemd unit
validation) is exercised by `ops/test/run_docker_test.sh` in an Ubuntu 24.04 amd64 container started with
`--network none`. The systemd services themselves (start/stop under systemd, unit hardening) and a real
LAN with client devices still need to be checked on a physical or VM server — see `Ai.md` for status.

## 9. Enable Phase 21 travel tracking

Run the release migrations, then generate a dedicated Fernet key using
`python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
in the CRM virtual environment. Supply it as `CRM_TRAVEL_DATA_KEYS` through the service
environment and restart the CRM. On the standard systemd install, add an `EnvironmentFile`
override for a separate root-only file (mode `0600`). Keep it outside the standard
`crm.env` backup. Keep a separate secured copy of the keys and restore them alongside a
database recovery. A missing or invalid key makes encrypted reads and writes unavailable.
The setting accepts comma-separated keys, newest first. Retain older keys for any records
or retained backups still encrypted with them.

Use the standard HTTPS Caddy/Gunicorn WSGI deployment with debug disabled and without proxy
request-body logging or disk buffering. Phase 21 upload bodies stay in application memory and
are encrypted before insertion into PostgreSQL. File format checks use signatures and downloads
are attachments. Handle downloaded copies according to your document retention policy.

For document access, grant `travel.access_travel_documents` to selected staff via Django
permissions in the application's management shell. Owners have document access by role.
The permission also requires the customer's existing scope and recorded consent.

## 10. Travel voucher PDF font

Voucher PDF generation is local to the CRM. The bundled font covers common Latin text.
For additional scripts, set `CRM_VOUCHER_FONT` in the CRM service environment to the absolute
path of a readable TrueType font that covers the names and terms staff enter, then restart the
service. A voucher is held for correction if the configured font cannot display a character.
Changing the font affects new issues only. Previously issued versions retain their original PDF.

## 11. Set up Tally and Zoho Books

Apply the integration migration. In the CRM, sign in as an owner and open
**Integrations → Accounting exports**. Set the provider mapping before enabling it.
Use an existing party ledger or contact ID when queuing an issued invoice. Create and
verify the required accounts, items and tax records in the accounting product first.

**TallyPrime:** Use an INR company with a Sales voucher type that preserves supplied voucher
numbers. Configure duplicate-number rejection and avoid automatic overwrite. Start in a
disposable Tally company on the actual target version. Import the CRM's XML once, then
export that saved Sales voucher with the master ID and ledger entries and upload it to the
CRM for comparison. The aggregate import summary alone does not show which voucher was
created. If the CRM flags a second master ID, inspect the company for duplicates before
confirming the original voucher again.

**Zoho Books India:** Put `ZOHO_BOOKS_ENABLED`, `ZOHO_BOOKS_CLIENT_ID`,
`ZOHO_BOOKS_CLIENT_SECRET`, `ZOHO_BOOKS_REFRESH_TOKEN`, and
`ZOHO_BOOKS_ORGANIZATION_ID` in the protected CRM service environment. Obtain the refresh
token outside the CRM using the India data center with `ZohoBooks.invoices.READ`,
`ZohoBooks.invoices.CREATE` and `ZohoBooks.settings.READ`. Add `ZohoBooks.contacts.READ`
when verifying registered recipients. Configure the sales account, existing service item and
applicable tax or tax-group IDs in the owner mapping. Restart the services after changing
their environment. Enable the owner mapping only when the destination is ready.

Use a test organization and synthetic invoice before any live rollout. Confirm that the
expected Sales accounts and GST amounts match and that Zoho creates a draft without sending
email. After an uncertain create, use **Look up existing draft** from the export. Search in
Zoho before resolving any conflict. An empty lookup does not prove the create never happened.
The CRM will not retry a create after that point. Real provider acceptance remains unverified.

## Phase 30 integration operations

Use the [integration operations guide](integration-operations.md) for the queue encryption
migration, key rotation, signed webhook rate limits, storage verification, worker monitoring
and optional loopback-only Ollama setup. Keep PostgreSQL and the CRM on the existing private
network. Provisioning a public HTTPS gateway requires separate deployment approval.

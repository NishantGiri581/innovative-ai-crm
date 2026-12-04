# Phase 30 local integration operations

Phase 29 was accepted before Phase 30 local work began. The existing LAN Caddy configuration,
offline CRM and local PostgreSQL boundary apply. A public HTTPS gateway requires separate deployment
approval and is outside this local change.

## Signed intake and rate limits

The existing WhatsApp, Meta Lead Ads, Razorpay and signed relay routes verify their existing
provider signatures against the exact incoming bytes before accepting an event. Signed relay
requests also require the existing timestamp window. The application returns `413` for bodies over
128 KiB, `403` for invalid signatures, and `429` with `Retry-After` when a route and client exhaust the
current one-minute window. The default is 120 requests per minute. Set
`CRM_WEBHOOK_REQUESTS_PER_MINUTE` to adjust it. Keep the trusted-proxy setting enabled only behind
the existing trusted proxy. Worker cleanup removes old counters.

## Encrypted queues and recovery

The migration encrypts existing inbox payloads, outbox payloads and outbox results with
authenticated encryption. Provider, state, timestamps, idempotency keys and matching references
remain available for queue operations. PostgreSQL and its backups remain private. Treat backups
from before the migration as plaintext queue backups.

The installation secret supplies a domain-separated default key. For independent queue keys,
set `CRM_QUEUE_KEYS` to comma-separated Fernet keys in the protected service environment. The
first key writes new data. Older keys and domain-separated Django fallback keys can read prior
records. Keep the configuration consistent across the web and worker services. Retain keys
needed for backups. To rotate a dedicated key, install the new key first with the old key still
configured, restart both services, run the verification command with `--rewrap-queues`, and verify
before retiring the old key from active use. Stop the app and worker for migrations and rollbacks
that change the stored queue format.

```sh
python manage.py verify_secure_storage
python manage.py verify_secure_storage --rewrap-queues
```

The command authenticates queue entries and existing encrypted travel documents, travel identifiers
and communication attachments without printing their contents. Only queue values are rewrapped
by this command. Travel and communication documents retain their separate key settings.

The outbox runs linked records in committed queue-ID order per provider while earlier rows are
queued or syncing. Unrelated records can make progress independently. The worker retains the
existing bounded backoff for retryable outbound work. Meta's read-only lookup retries network
errors, rate limits and server errors with bounded delays before owner review. Interrupted
financial or message sends are held where the provider may already have accepted them.

Owners can open **Integrations → Queue health and reconciliation** to see per-provider counts,
oldest waiting records, the worker heartbeat and the greatest processed and sent IDs observed.
These IDs are health checkpoints. Recovery still uses each row's state, since different records
can complete out of order. The page flags a worker that has not completed a cycle for 15 minutes.
Owners can record evidence from an ambiguous send without resending it or asserting confirmed
delivery. Razorpay and accounting retain their existing provider-specific reconciliation screens.

## Optional local model

The rule-based assistant works by default. Set `CRM_OLLAMA_ENABLED=true` and
`CRM_OLLAMA_MODEL` to an installed local model tag for optional internal summaries. Run Ollama on
`127.0.0.1:11434` with `OLLAMA_NO_CLOUD=1` and deny its outbound network access at runtime.
The adapter sends only the selected report key and aggregate counts from verified,
permission-scoped reports. It sends no names, notes, documents, customer addresses or raw
user prompts. The app renders the result as text and records a separate human review.

The model has no transaction, booking, or messaging executor. Financial changes, bookings
and external sends use the existing human-controlled approval paths. See
[Ollama local-only configuration](https://docs.ollama.com/faq#how-do-i-disable-ollamas-cloud-features).

## Run the checks

Use the normal test suite, Django deployment check, and `verify_secure_storage` on a disposable
database. CI audits locked dependencies and exports a CycloneDX SBOM as a build artifact. See
[performance evidence](performance.md) and the [reference-server load workflow](../loadtests/README.md)
for the separate 1,000-concurrent-user acceptance test.

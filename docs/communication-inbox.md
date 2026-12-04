# Phase 28 communication inbox

Open **Communication inbox** from the staff navigation. Each conversation belongs to a travel
enquiry and uses its current branch. The initial assignment follows the enquiry's staff member.
Owners and in-scope managers can assign the inbox conversation independently to active staff
eligible for that branch. A transfer to another branch resets inbox assignment to the enquiry's
new assignee. Sales staff can open their assigned conversations in branches they belong to. The
link to the enquiry still requires the usual enquiry permission.

## History and unread messages

The timeline combines accepted website, WhatsApp, Meta Lead Ads, email, Telegram, Google and
telephony intake with CRM-originated email and WhatsApp tasks linked to an enquiry. Unknown
senders use the existing Phase 27 customer and enquiry matching rules. Provider replay cannot
add another timeline entry for the same accepted event. The migration includes existing
lead-linked tasks, exact text from earlier WhatsApp timeline entries, and source and time for
older inbox rows whose original payload was cleared.

Unread status belongs to each staff member. **Mark read through this page** acknowledges only
messages through the displayed position, so newer arrivals remain unread. Notes, assignments,
acknowledgements, downloads, approvals and delivery changes create audit entries without
copying message text, recipient addresses or attachment contents into the audit fields.

## Drafts and delivery

Quick replies and the local rule-based assistant produce editable drafts. The assistant uses the
latest inbound text to select a response. It does not make a network request, use a paid API or
send the draft. A staff member must review the destination and text and explicitly approve
queueing. Customer replies are text-only and target the sender stored on an eligible inbound
event. Email requires the existing SMTP configuration and a sender provided by the authenticated
email relay. WhatsApp requires the original business number, configured send credentials and a
signed inbound message within the 24-hour reply window. The outbox rechecks the approved
recipient, staff access and current eligibility before dispatch. Other sources remain visible
in the inbox and support internal notes and draft text.

The timeline records receipt, queue and send times. WhatsApp receipts update the relevant
outbound message without rolling a read or delivered state backward. SMTP confirms that the
mail backend accepted the message for sending. Recipient delivery or reading is not inferred
from SMTP acceptance. If an approved send is interrupted or its result is uncertain, check the
provider before approving another reply. The outbox holds the task for review instead of
automatically resending it.

## Internal attachments

Set `CRM_MESSAGE_ATTACHMENT_KEYS` through the protected service environment and restart the
web service. Generate a dedicated key with
`python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`.
To rotate, place the newest key first in the comma-separated list and retain the older keys
needed for current attachments and backups.

Each internal note accepts one PDF, PNG or JPEG up to 4 MiB. The inbox checks the extension,
type and file signature, bounds the upload before parsing, and encrypts it in memory before
writing to the database. It stores ciphertext without the original filename. Downloads require
conversation access and use an audited attachment response with caching disabled. Missing or
invalid keys make attachment writes or downloads unavailable. Provider media stays in the
provider inbox. Customer replies never send internal files.

## Verification

The tests use synthetic messages and files, mocked provider sends and a disposable PostgreSQL
database. They cover replay-safe unread state, assignment and branch permissions, attachment
encryption and access, approval, delivery callbacks, and suppression of repeat sends after
an uncertain outcome. Live provider delivery is a separate check.

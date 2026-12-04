# Phase 29 marketing and workflow automation

Owners and managers open **Marketing & workflows** from the staff navigation. Owners create
campaigns, enter spend, approve copy and configure branch workflows. Managers see campaigns
and escalation queues only in their assigned branches. Staff can see the score and attribution
on each enquiry they can access.

## Attribution and reporting

Each enquiry has one recorded first touch. The inbox uses the provider campaign ID when
available, then the UTM campaign. It also preserves the supplied referral value. For existing
enquiries, the worker finds the earliest useful signed event still linked to the enquiry in its
branch. An owner or in-scope manager can record a campaign code or referral before first touch
is set. The campaign code is case-insensitive. Record a branch campaign with that code to link
its analytics. The branch and attribution are kept as recorded. Transferred enquiries are
excluded from the original branch's campaign views once their current branch differs.

Campaign analytics show total first-touch enquiries, active confirmed or completed bookings,
recorded INR spend, cost per lead, cost per booking and breakdowns by source and referral.
Cancelled bookings do not count. Cost per outcome divides entered spend by the respective
count and displays an empty value when the count is zero. The dashboard also counts referrals
with no campaign code. Source and conversion counts do not depend on marketing consent.

## Consent and segmentation

From a customer profile, open **Marketing consent** to record an affirmative opt-in or
withdrawal, with evidence. Email and WhatsApp are separate. An inbound enquiry, an existing
booking or a consent record for travel documents does not grant marketing consent.
The audience requires a recorded opt-in for the customer's current address and excludes
suppressed destinations. Filters include channel, lead source, enquiry status, minimum score
and city. Results are restricted to the campaign branch and list each eligible destination once.

An opt-out suppresses that destination for all duplicate records, including other branches.
Only an owner can reinstate it after recording a fresh affirmative opt-in for that customer.
Older consents for other records stay ineligible after reinstatement. Contact changes without a
matching consent are ineligible. The screen shows consent history, and audit events identify
the decision, actor and branch without copying a destination or evidence text into the audit log.

## Scoring and SLA

The evaluator applies scoring rules v1 and saves each rule's points. A positive score requires
recorded evidence. Rule evaluations and audits do not use protected or demographic fields.

| Rule | Maximum points |
|---|---:|
| Customer phone or email | 20 |
| Enquiry requirement recorded | 15 |
| Positive budget or expected value | 20 |
| Both travel dates recorded | 20 |
| Campaign or referral attribution in this branch | 15 |
| Staff contact recorded | 10 |

Scoring and historical attribution run locally. Branch workflow actions are disabled by default.
An owner can enable them with a first-response deadline between 5 minutes and 48 hours from
enquiry creation. The workflow preserves an eligible assignee, repairs out-of-branch or inactive
assignments with the existing sales/manager/owner routing order, and adds a first internal
follow-up when the enquiry has no follow-up history and still awaits a staff response.
An inbound message or an automatically scheduled task does not meet the SLA. A staff contact
entry or an approved inbox reply recorded as sent does.

The manager queue records one first-response escalation per enquiry and branch. It assigns the
escalation to an active branch manager, with an owner fallback, and resolves it when staff
respond, the enquiry closes or the branch changes. A late response records the breach even when
it arrives before the next evaluation. The existing periodic worker runs the evaluator and
prioritizes unevaluated overdue SLAs. To run just the local evaluation from the console, use
`python manage.py process_marketing_workflows --limit 100`.

## Marketing drafts

`CRM_MARKETING_ASSISTANT_ENABLED` is off by default. When enabled, local rules use aggregate
campaign context to suggest wording. Staff can also save manual copy. Only an owner can
explicitly approve a saved draft for internal use. Approval records the exact wording and
does not enqueue delivery. Phase 29 includes no paid service, provider integration or campaign
send action. Review the current consent-filtered audience whenever planning outreach.

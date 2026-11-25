from django.conf import settings
from django.db import models
from django.db.models import Q


class Channel(models.TextChoices):
    CALL = "call", "Phone call"
    WHATSAPP = "whatsapp", "WhatsApp"
    VISIT = "visit", "Showroom / office visit"
    MEETING = "meeting", "Meeting"
    EMAIL = "email", "Email"
    OTHER = "other", "Other"


class Outcome(models.TextChoices):
    CONNECTED = "connected", "Spoke to customer"
    INTERESTED = "interested", "Interested — moving ahead"
    CALLBACK = "callback", "Asked to call back"
    NO_ANSWER = "no_answer", "No answer"
    BUSY = "busy", "Busy / switched off"
    MESSAGE_SENT = "message_sent", "Message sent"
    VISITED = "visited", "Customer visited"
    NOT_INTERESTED = "not_interested", "Not interested"
    WRONG_NUMBER = "wrong_number", "Wrong number"


class FollowUp(models.Model):
    """A scheduled follow-up on an enquiry.

    At most one *pending* follow-up per enquiry (DB constraint), so "next follow-up" is
    always unambiguous and repeat submits cannot create duplicates. ``branch`` and
    ``assigned_to`` mirror the enquiry for indexed, permission-scoped lists; they are
    updated together with the enquiry on reassignment.
    """

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        DONE = "done", "Done"
        CANCELLED = "cancelled", "Cancelled"

    lead = models.ForeignKey("leads.Lead", on_delete=models.CASCADE, related_name="followups")
    branch = models.ForeignKey("organizations.Branch", on_delete=models.PROTECT, related_name="+")
    assigned_to = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="followups")
    due_at = models.DateTimeField()
    channel = models.CharField(max_length=20, choices=Channel.choices, default=Channel.CALL)
    purpose = models.CharField(max_length=200, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)

    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    completed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    outcome = models.CharField(max_length=20, choices=Outcome.choices, blank=True)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["due_at", "id"]
        indexes = [
            models.Index(fields=["assigned_to", "status", "due_at"], name="followup_assignee_due_idx"),
            models.Index(fields=["branch", "status", "due_at"], name="followup_branch_due_idx"),
            models.Index(fields=["status", "due_at"], name="followup_status_due_idx"),
            models.Index(fields=["status", "-completed_at"], name="followup_done_recent_idx"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["lead"], condition=Q(status="pending"), name="followup_one_pending_per_lead"
            ),
            models.CheckConstraint(
                condition=Q(status="pending") | Q(completed_at__isnull=False), name="followup_closed_has_time"
            ),
        ]

    def __str__(self) -> str:
        return f"Follow-up on lead #{self.lead_id} at {self.due_at:%Y-%m-%d %H:%M}"

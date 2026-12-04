"""Integrations: a durable outbox/inbox so the CRM can work offline and still talk to external
services once it reconnects, plus the settings for the first integration (the public website
enquiry form).

Design:
* ``OutboundTask`` is a durable queue of outbound work (send a WhatsApp message, email a
  quotation, sync a calendar event, push an accounting entry, ...). A background job
  (``manage.py process_outbox``) claims queued tasks and hands them to a provider adapter.
  Nothing is sent synchronously from a request, so the CRM stays usable even when every
  provider is unreachable.
* ``InboundEvent`` is a durable inbox for events a provider delivers (a WhatsApp delivery
  receipt, a payment webhook, a lead-ads submission, ...). ``(provider, external_event_id)``
  is unique, so a provider's retried/replayed delivery is recorded once and processed once,
  even across app restarts.
* Every provider adapter is a plain Python function registered in ``apps.integrations.adapters``.
  Implemented adapters remain disabled until their required credentials and provider setup exist.
"""

from __future__ import annotations

from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.utils import timezone

from .queue_crypto import EncryptedQueueJSONField


class Provider(models.TextChoices):
    WEBSITE = "website", "Website enquiry form"
    WHATSAPP = "whatsapp", "WhatsApp Business"
    FACEBOOK_LEADS = "facebook_leads", "Facebook/Instagram Lead Ads"
    EMAIL = "email", "Email"
    TELEGRAM = "telegram", "Telegram"
    GOOGLE = "google", "Google lead forms"
    GOOGLE_CALENDAR = "google_calendar", "Google Calendar"
    RAZORPAY = "razorpay", "Razorpay"
    TALLY = "tally", "Tally"
    ZOHO_BOOKS = "zoho_books", "Zoho Books"
    TELEPHONY = "telephony", "Cloud telephony"
    TRAVEL_SUPPLIER = "travel_supplier", "Travel supplier"


class IntegrationSettings(models.Model):
    """One row per installation (like ``Business``): which integrations are turned on and how
    the ones that need a local routing rule (the website form has no logged-in staff member to
    pick a branch/assignee) are configured. Provider credentials are never stored here — they
    come from environment variables (see docs) so they stay out of the database and git."""

    SINGLETON_ID = 1

    id = models.PositiveSmallIntegerField(primary_key=True, default=SINGLETON_ID, editable=False)
    website_enabled = models.BooleanField(
        default=False, help_text="Accept enquiries posted from the business's public website."
    )
    website_intake_branch = models.ForeignKey(
        "organizations.Branch",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="Branch used for automated inbound enquiries.",
    )
    website_round_robin_cursor = models.PositiveIntegerField(
        default=0, editable=False, help_text="Internal: which eligible staff member is due the next lead."
    )
    facebook_leads_enabled = models.BooleanField(
        default=False,
        help_text="Accept leads from connected Facebook/Instagram Lead Ads forms (needs META_* set in crm.env).",
    )
    google_calendar_enabled = models.BooleanField(
        default=False, help_text="Sync pending follow-ups to Google Calendar (needs GOOGLE_* set in crm.env)."
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = "integration settings"
        constraints = [models.CheckConstraint(condition=models.Q(id=1), name="integrationsettings_singleton")]

    def __str__(self) -> str:
        return "Integration settings"

    @classmethod
    def current(cls) -> IntegrationSettings:
        obj, _ = cls.objects.get_or_create(pk=cls.SINGLETON_ID)
        return obj


class PublicIntakeAttempt(models.Model):
    """Every public-form submission attempt (accepted or not), used for rate limiting. Mirrors
    ``apps.accounts.models.LoginAttempt``: counted in a sliding window per IP, never holds the
    submitted data itself."""

    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["ip_address", "created_at"], name="intakeattempt_ip_idx")]

    def __str__(self) -> str:
        return f"Public form attempt from {self.ip_address} at {self.created_at:%Y-%m-%d %H:%M}"


class OutboundTask(models.Model):
    """One durable unit of outbound work. Created inside the same transaction as the CRM change
    it is about, so a crash before commit means neither happened, and a crash after means the
    task is safely queued for the next run of ``process_outbox``."""

    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        SYNCING = "syncing", "Syncing"
        SENT = "sent", "Synced"
        FAILED = "failed", "Failed"
        NEEDS_ATTENTION = "needs_attention", "Needs attention"

    provider = models.CharField(max_length=20, choices=Provider.choices)
    kind = models.CharField(max_length=40, help_text="What this task does, e.g. send_quotation.")
    payload = EncryptedQueueJSONField(domain="outbox-body", default=dict, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.QUEUED, db_index=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    max_attempts = models.PositiveSmallIntegerField(default=5)
    last_error = models.TextField(blank=True)
    provider_reference = models.CharField(
        max_length=120, blank=True, help_text="The provider's own id for this, once sent (message id, event id, ...)."
    )
    result = EncryptedQueueJSONField(
        domain="outbox-result",
        default=dict,
        blank=True,
        help_text="Extra provider response data beyond a single reference id, e.g. a URL.",
    )
    # A caller-supplied key (e.g. "payment:482:reminder") makes re-enqueuing the same work a
    # no-op instead of a duplicate send, the way the rest of the app uses creation_token.
    idempotency_key = models.CharField(max_length=200, unique=True)

    content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE, null=True, blank=True)
    object_id = models.PositiveIntegerField(null=True, blank=True)
    related_object = GenericForeignKey("content_type", "object_id")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    next_attempt_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["next_attempt_at", "id"]
        indexes = [
            models.Index(fields=["status", "next_attempt_at"], name="outboundtask_due_idx"),
            models.Index(fields=["content_type", "object_id"], name="outboundtask_target_idx"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["provider_reference"],
                condition=~models.Q(provider_reference="") & models.Q(provider="razorpay"),
                name="razorpay_provider_reference_unique",
            )
        ]

    def __str__(self) -> str:
        return f"{self.get_provider_display()} · {self.kind} · {self.get_status_display()}"

    def mark_failed(self, error: str) -> None:
        self.attempts += 1
        self.last_error = error[:4000]
        if self.attempts >= self.max_attempts:
            self.status = self.Status.NEEDS_ATTENTION
        else:
            self.status = self.Status.QUEUED
            # Exponential backoff: 1, 2, 4, 8, 16 minutes, capped by max_attempts.
            self.next_attempt_at = timezone.now() + timezone.timedelta(minutes=2 ** min(self.attempts, 8))
        self.save(update_fields=["attempts", "last_error", "status", "next_attempt_at", "updated_at"])

    def mark_sent(self, provider_reference: str = "", result: dict | None = None) -> None:
        self.status = self.Status.SENT
        self.provider_reference = provider_reference
        if result is not None:
            self.result = result
        self.save(update_fields=["status", "provider_reference", "result", "updated_at"])


class InboundEvent(models.Model):
    """One event a provider delivered (webhook, polled pull, ...). ``(provider,
    external_event_id)`` is unique, so a provider's at-least-once delivery is processed
    exactly once here even if it is retried or arrives out of order."""

    class Status(models.TextChoices):
        RECEIVED = "received", "Received"
        PROCESSED = "processed", "Processed"
        FAILED = "failed", "Failed"
        IGNORED_DUPLICATE = "ignored_duplicate", "Duplicate (ignored)"

    provider = models.CharField(max_length=20, choices=Provider.choices)
    external_event_id = models.CharField(max_length=200)
    payload = EncryptedQueueJSONField(domain="inbox-body", default=dict, blank=True)
    payment_reference = models.CharField(max_length=120, blank=True, editable=False)
    attempts = models.PositiveSmallIntegerField(default=0)
    next_attempt_at = models.DateTimeField(default=timezone.now)
    intake_branch = models.ForeignKey("organizations.Branch", on_delete=models.PROTECT, null=True, blank=True)
    lead = models.ForeignKey(
        "leads.Lead", on_delete=models.SET_NULL, null=True, blank=True, related_name="inbound_events"
    )
    attribution = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.RECEIVED, db_index=True)
    error = models.TextField(blank=True)
    received_at = models.DateTimeField(auto_now_add=True)
    processed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["provider", "external_event_id"], name="inboundevent_unique_per_provider")
        ]
        ordering = ["-received_at"]
        indexes = [
            models.Index(fields=["status", "next_attempt_at"], name="inbox_retry_due_idx"),
            models.Index(fields=["provider", "payment_reference"], name="inbox_payment_lookup_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.get_provider_display()} · {self.external_event_id} · {self.get_status_display()}"

    def save(self, *args, **kwargs):
        fields = kwargs.get("update_fields")
        if self.provider == Provider.RAZORPAY and (fields is None or "payload" in fields):
            self.payment_reference = str(self.payload.get("payment_id") or "")[:120]
            if fields is not None:
                kwargs["update_fields"] = {*fields, "payment_reference"}
        return super().save(*args, **kwargs)


ACCOUNTING_PROVIDERS = [(Provider.TALLY, Provider.TALLY.label), (Provider.ZOHO_BOOKS, Provider.ZOHO_BOOKS.label)]


class WebhookWindow(models.Model):
    route = models.CharField(max_length=24)
    client_key = models.CharField(max_length=64)
    window = models.DateTimeField(db_index=True)
    count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["route", "client_key", "window"], name="webhook_window_unique"),
        ]

    def __str__(self):
        return f"{self.route} webhook rate window #{self.pk}"


class QueueCheckpoint(models.Model):
    name = models.CharField(max_length=40, primary_key=True)
    last_started_at = models.DateTimeField(null=True)
    last_completed_at = models.DateTimeField(null=True)
    latest_processed_inbound_id = models.PositiveBigIntegerField(default=0)
    latest_sent_outbound_id = models.PositiveBigIntegerField(default=0)

    def __str__(self):
        return self.name


class QueueReconciliation(models.Model):
    task = models.OneToOneField(OutboundTask, on_delete=models.PROTECT, related_name="reconciliation")
    evidence = models.CharField(max_length=300)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    reviewed_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Queue reconciliation #{self.pk}"


class Conversation(models.Model):
    lead = models.OneToOneField("leads.Lead", on_delete=models.CASCADE, related_name="conversation")
    assigned_to = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    last_activity_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-last_activity_at", "-id"]

    def __str__(self):
        return f"Conversation for enquiry #{self.lead_id}"


class Communication(models.Model):
    class Direction(models.TextChoices):
        INBOUND = "inbound", "Inbound"
        OUTBOUND = "outbound", "Outbound"
        NOTE = "note", "Internal note"

    class Delivery(models.TextChoices):
        SENT = "sent", "Sent"
        DELIVERED = "delivered", "Delivered"
        READ = "read", "Read"
        FAILED = "failed", "Failed"

    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name="timeline")
    direction = models.CharField(max_length=8, choices=Direction.choices)
    provider = models.CharField(max_length=20, choices=Provider.choices, blank=True)
    body = models.TextField(blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    inbound_event = models.OneToOneField(InboundEvent, on_delete=models.SET_NULL, null=True, related_name="+")
    outbox_task = models.OneToOneField(OutboundTask, on_delete=models.PROTECT, null=True, related_name="communication")
    historical_activity = models.OneToOneField("leads.Activity", on_delete=models.SET_NULL, null=True, related_name="+")
    reply_to = models.ForeignKey("self", on_delete=models.SET_NULL, null=True, related_name="+")
    reply_address = models.CharField(max_length=254, blank=True)
    reply_until = models.DateTimeField(null=True)
    provider_account = models.CharField(max_length=120, blank=True)
    received_at = models.DateTimeField(null=True)
    occurred_at = models.DateTimeField(default=timezone.now)
    sent_at = models.DateTimeField(null=True)
    delivery = models.CharField(max_length=10, choices=Delivery.choices, blank=True)
    delivery_at = models.DateTimeField(null=True)

    class Meta:
        indexes = [models.Index(fields=["conversation", "direction", "id"], name="comm_thread_direction_idx")]

    def __str__(self):
        return f"{self.get_direction_display()} entry #{self.pk}"


class ConversationRead(models.Model):
    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name="+")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    through = models.PositiveBigIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["conversation", "user"], name="conversation_one_read_per_user"),
        ]

    def __str__(self):
        return f"Conversation #{self.conversation_id} read position for staff #{self.user_id}"


class CommunicationAttachment(models.Model):
    message = models.OneToOneField(Communication, on_delete=models.CASCADE, related_name="attachment")
    media_type = models.CharField(max_length=32)
    ciphertext = models.BinaryField()

    def __str__(self):
        return f"Communication attachment #{self.pk}"


class AccountingProfile(models.Model):
    """Owner-selected chart mappings. OAuth credentials are never stored here."""

    provider = models.CharField(max_length=20, choices=ACCOUNTING_PROVIDERS, primary_key=True)
    enabled = models.BooleanField(default=False)
    mapping = models.JSONField(default=dict)

    def __str__(self):
        return self.get_provider_display()


class AccountingExport(models.Model):
    invoice = models.ForeignKey("travel.TravelInvoice", on_delete=models.PROTECT)
    task = models.OneToOneField(OutboundTask, on_delete=models.PROTECT, related_name="accounting_export")
    provider = models.CharField(max_length=20, choices=ACCOUNTING_PROVIDERS)
    target = models.CharField(max_length=150)
    party = models.CharField(max_length=150)
    mapping = models.JSONField(default=dict)
    queued_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    queued_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]
        constraints = [
            models.UniqueConstraint(fields=["invoice", "provider"], name="accounting_export_invoice_provider_unique"),
        ]

    def __str__(self):
        return f"Accounting export #{self.pk}"

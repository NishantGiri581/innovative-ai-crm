"""Staff inbox screens and permission-scoped actions."""

import uuid

from cryptography.fernet import InvalidToken
from django import forms
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.http import HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import content_disposition_header
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_POST

from apps.accounts.assignment import can_reassign
from apps.accounts.permissions import assignable_staff
from apps.audit.services import record_event
from apps.leads.models import Lead
from apps.leads.selectors import leads_for

from . import communications as inbox
from .communication_files import (
    FILE_TYPES,
    NOTE_REQUEST_LIMIT,
    AttachmentUnavailable,
    NoteForm,
    attachment_cipher,
)
from .models import Communication, CommunicationAttachment, ConversationRead


class ReadForm(forms.Form):
    through = forms.IntegerField(min_value=1, max_value=2**63 - 1)


class ReplyForm(forms.Form):
    token = forms.UUIDField(widget=forms.HiddenInput)
    inbound_id = forms.IntegerField(min_value=1, max_value=2**63 - 1, widget=forms.HiddenInput)
    body = forms.CharField(max_length=4096, widget=forms.Textarea(attrs={"rows": 4}))
    approve = forms.BooleanField(label="I reviewed this reply and approve sending it to this customer.")


class AssignmentForm(forms.Form):
    assignee = forms.ModelChoiceField(queryset=None)

    def __init__(self, *args, user, thread, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["assignee"].queryset = assignable_staff(user, thread.lead.branch)
        self.initial["assignee"] = thread.assigned_to_id


def _threads(user):
    return inbox.conversations_for(user).select_related("lead__customer", "lead__branch", "assigned_to")


@never_cache
@login_required
@require_GET
def index(request):
    threads = inbox.with_unread(_threads(request.user), request.user)
    unread_only = request.GET.get("unread") == "1"
    if unread_only:
        threads = threads.filter(unread=True)
    page = Paginator(threads, 30).get_page(request.GET.get("page"))
    return render(request, "communications/list.html", {"page": page, "unread_only": unread_only})


def _render_detail(request, thread, *, status=200, error="", note_form=None, reply_form=None):
    timeline = (
        thread.timeline.select_related("actor", "outbox_task", "attachment")
        .defer(
            "attachment__ciphertext",
            "outbox_task__payload",
            "outbox_task__result",
        )
        .order_by("-pk")
    )
    page = Paginator(timeline, 40).get_page(request.GET.get("page"))
    read_through = max((row.pk for row in page if row.direction == Communication.Direction.INBOUND), default=None)
    read_position = (
        ConversationRead.objects.filter(
            conversation=thread,
            user=request.user,
        )
        .values_list("through", flat=True)
        .first()
        or 0
    )
    latest_inbound = thread.timeline.filter(direction=Communication.Direction.INBOUND).order_by("-pk").first()
    senders = (
        thread.timeline.filter(
            direction=Communication.Direction.INBOUND,
            provider__in=inbox.REPLY_CHANNELS,
        )
        .exclude(reply_address="")
        .order_by("-pk")
    )
    reply_to = senders.first()
    if reply_form is not None:
        # Show validation errors next to the exact recipient on the submitted draft.
        try:
            sender_id = reply_form.fields["inbound_id"].clean(reply_form.data.get("inbound_id"))
        except ValidationError:
            reply_to = None
        else:
            reply_to = senders.filter(pk=sender_id).first()
    can_reply = inbox.reply_available(reply_to)
    draft = request.GET.get("draft")
    draft_text = (
        inbox.suggest_reply(latest_inbound.body)
        if draft == "suggest" and latest_inbound
        else inbox.QUICK_REPLIES.get(draft, "")
    )
    if reply_form is None and reply_to:
        reply_form = ReplyForm(
            auto_id="id_reply_%s",
            initial={
                "body": draft_text,
                "token": uuid.uuid4(),
                "inbound_id": reply_to.pk,
            },
        )
    return render(
        request,
        "communications/detail.html",
        {
            "thread": thread,
            "page": page,
            "unread": latest_inbound is not None and latest_inbound.pk > read_position,
            "read_through": read_through,
            "show_mark_read": read_through is not None and read_through > read_position,
            "can_view_lead": leads_for(request.user).filter(pk=thread.lead_id).exists(),
            "assignment_form": AssignmentForm(user=request.user, thread=thread) if can_reassign(request.user) else None,
            "note_form": note_form or NoteForm(auto_id="id_note_%s"),
            "reply_form": reply_form,
            "reply_to": reply_to,
            "can_reply": can_reply,
            "draft_text": draft_text,
            "quick_replies": inbox.QUICK_REPLIES,
            "error": error,
        },
        status=status,
    )


@never_cache
@login_required
@require_GET
def detail(request, lead_id):
    thread = get_object_or_404(_threads(request.user), lead_id=lead_id)
    return _render_detail(request, thread)


def _mark_read(request, thread):
    form = ReadForm(request.POST)
    if not form.is_valid():
        return HttpResponseBadRequest("Choose a valid message.")
    through = form.cleaned_data["through"]
    get_object_or_404(thread.timeline, pk=through, direction=Communication.Direction.INBOUND)
    record, created = ConversationRead.objects.get_or_create(
        conversation=thread,
        user=request.user,
        defaults={"through": through},
    )
    if not created and record.through >= through:
        return None
    if not created:
        record.through = through
        record.save(update_fields=["through"])
    record_event(request, "communications.read", target=thread, branch=thread.lead.branch, changes={"through": through})
    return None


def _assign(request, thread):
    if not can_reassign(request.user):
        raise PermissionDenied
    form = AssignmentForm(request.POST, user=request.user, thread=thread)
    if not form.is_valid():
        return _render_detail(request, thread, status=400, error="Choose an active staff member in this branch.")
    assignee = form.cleaned_data["assignee"]
    if thread.assigned_to_id != assignee.pk:
        previous = thread.assigned_to_id
        thread.assigned_to = assignee
        thread.save(update_fields=["assigned_to"])
        record_event(
            request,
            "communications.assigned",
            target=thread,
            branch=thread.lead.branch,
            changes={"assigned_to": [previous, assignee.pk]},
        )
    return None


def _note(request, thread):
    form = NoteForm(request.POST, request.FILES, auto_id="id_note_%s")
    # A note can carry one attachment. Never silently discard extra files.
    if any(key != "file" for key in request.FILES) or len(request.FILES.getlist("file")) > 1:
        return HttpResponseBadRequest("Attach at most one file.")
    if not form.is_valid():
        return _render_detail(request, thread, status=400, note_form=form)
    upload = form.cleaned_data["file"]
    if upload:
        try:
            ciphertext = attachment_cipher().encrypt(upload.read())
        except AttachmentUnavailable:
            return _render_detail(request, thread, status=503, error="Encrypted attachment storage is unavailable.")
    message = thread.timeline.create(
        direction=Communication.Direction.NOTE,
        actor=request.user,
        body=form.cleaned_data["body"],
    )
    if upload:
        CommunicationAttachment.objects.create(message=message, media_type=upload.content_type, ciphertext=ciphertext)
    inbox.touch(thread)
    record_event(
        request,
        "communications.note_added",
        target=message,
        branch=thread.lead.branch,
        changes={"attachment": bool(upload)},
    )
    return None


def _reply(request, thread):
    form = ReplyForm(request.POST, auto_id="id_reply_%s")
    if request.FILES:
        return HttpResponseBadRequest("Customer replies support text. Use an internal note for files.")
    if not form.is_valid():
        return _render_detail(request, thread, status=400, reply_form=form)
    data = form.cleaned_data
    sender = get_object_or_404(thread.timeline, pk=data["inbound_id"], direction=Communication.Direction.INBOUND)
    try:
        inbox.queue_reply(request, thread, sender, data["body"], data["token"])
    except ValueError as exc:
        return _render_detail(request, thread, status=400, error=str(exc), reply_form=form)
    return None


ACTIONS = {"read": _mark_read, "assign": _assign, "note": _note, "reply": _reply}


@never_cache
@login_required
@require_POST
@sensitive_post_parameters()
@transaction.atomic
def action(request, lead_id):
    # Lock in the same order as inbound processing and lead transfers.
    get_object_or_404(
        Lead.objects.select_for_update(), pk=lead_id, conversation__in=inbox.conversations_for(request.user)
    )
    thread = get_object_or_404(_threads(request.user).select_for_update(of=("self",)), lead_id=lead_id)
    operation = ACTIONS.get(request.POST.get("action"))
    if operation is None:
        return HttpResponseBadRequest("Unknown inbox action.")
    return operation(request, thread) or redirect("communications:detail", lead_id=thread.lead_id)


action.private_upload_limit = NOTE_REQUEST_LIMIT


@never_cache
@login_required
@require_GET
@transaction.atomic
def attachment(request, lead_id, pk):
    get_object_or_404(
        Lead.objects.select_for_update(), pk=lead_id, conversation__in=inbox.conversations_for(request.user)
    )
    thread = get_object_or_404(_threads(request.user).select_for_update(of=("self",)), lead_id=lead_id)
    file = get_object_or_404(CommunicationAttachment, pk=pk, message__conversation=thread)
    try:
        content = attachment_cipher().decrypt(bytes(file.ciphertext))
        suffix = FILE_TYPES[file.media_type][0]
    except (AttachmentUnavailable, InvalidToken, KeyError):
        return HttpResponse("Encrypted attachment storage is unavailable.", status=503)
    record_event(request, "communications.attachment_downloaded", target=file, branch=thread.lead.branch)
    response = HttpResponse(content, content_type=file.media_type)
    response.headers["Content-Disposition"] = content_disposition_header(True, f"attachment-{file.pk}{suffix}")
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response

from django.db import migrations


def restore_history(apps, schema_editor):
    db = schema_editor.connection.alias
    conversations = apps.get_model("integrations", "Conversation").objects.using(db)
    messages = apps.get_model("integrations", "Communication").objects.using(db)
    inbound = apps.get_model("integrations", "InboundEvent").objects.using(db)
    outbound = apps.get_model("integrations", "OutboundTask").objects.using(db)
    activities = apps.get_model("leads", "Activity").objects.using(db)
    leads = apps.get_model("leads", "Lead").objects.using(db)

    def thread_for(lead, when):
        thread, _ = conversations.get_or_create(
            lead_id=lead.pk, defaults={"assigned_to_id": lead.assigned_to_id, "last_activity_at": when},
        )
        conversations.filter(pk=thread.pk, last_activity_at__lt=when).update(last_activity_at=when)
        return thread.pk

    # The older WhatsApp handler preserved exact text on the enquiry timeline.
    contacts = activities.filter(kind="contact", data__channel="WhatsApp (incoming)").select_related("lead")
    for activity in contacts.iterator():
        event_id = activity.data.get("inbound_event_id")
        event = (
            inbound.filter(pk=event_id, provider="whatsapp", lead_id=activity.lead_id).first()
            if type(event_id) is int else None
        )
        # Use the event link where Phase 27 saved it. Older timeline entries have only an activity link.
        source = {"inbound_event_id": event.pk} if event else {"historical_activity_id": activity.pk}
        messages.get_or_create(
            **source,
            defaults={
                "conversation_id": thread_for(activity.lead, activity.created_at),
                "direction": "inbound", "provider": "whatsapp", "body": activity.body,
                "historical_activity_id": activity.pk,
                "occurred_at": activity.created_at, "received_at": event.received_at if event else activity.created_at,
            },
        )

    # Phase 27 cleared processed lead payloads. Keep their source and receipt time without reconstructing text.
    for event in inbound.filter(
        lead__isnull=False, status="processed",
        provider__in=("website", "whatsapp", "facebook_leads", "email", "telegram", "google", "telephony"),
    ).exclude(pk__in=messages.exclude(inbound_event_id__isnull=True).values("inbound_event_id")).select_related(
        "lead"
    ).iterator():
        messages.get_or_create(
            inbound_event_id=event.pk,
            defaults={
                "conversation_id": thread_for(event.lead, event.received_at),
                "direction": "inbound", "provider": event.provider,
                "occurred_at": event.received_at, "received_at": event.received_at,
            },
        )

    for task in outbound.filter(
        provider__in=("email", "whatsapp"), content_type__app_label="leads", content_type__model="lead",
    ).iterator():
        lead = leads.filter(pk=task.object_id).first()
        if not lead:
            continue
        sent_at = task.updated_at if task.status == "sent" else None
        messages.get_or_create(
            outbox_task_id=task.pk,
            defaults={
                "conversation_id": thread_for(lead, task.created_at),
                "direction": "outbound", "provider": task.provider,
                "body": task.payload.get("body") or task.payload.get("text") or "",
                "occurred_at": task.created_at, "sent_at": sent_at,
                "delivery": "sent" if sent_at else "", "delivery_at": sent_at,
            },
        )


def release_activity_links(apps, schema_editor):
    messages = apps.get_model("integrations", "Communication").objects.using(schema_editor.connection.alias)
    messages.filter(historical_activity__isnull=False, inbound_event__isnull=True).delete()


class Migration(migrations.Migration):
    dependencies = [("integrations", "0009_communication_historical_activity")]

    operations = [migrations.RunPython(restore_history, release_activity_links)]

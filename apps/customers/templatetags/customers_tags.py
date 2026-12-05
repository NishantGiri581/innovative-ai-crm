from urllib.parse import urlencode

from django import template
from django.core.exceptions import ValidationError

from apps.customers.phone import format_phone, normalize_phone

register = template.Library()


@register.filter
def phone(value):
    return format_phone(value)


@register.filter
def whatsapp_draft(value):
    try:
        number = normalize_phone(value)[1:]
    except ValidationError:
        return ""
    draft = urlencode({"text": "Hi! I'm following up on your travel enquiry. Is this a good time to discuss it?"})
    return f"https://wa.me/{number}?{draft}"

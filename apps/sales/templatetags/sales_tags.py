from django import template

from apps.sales.money import format_money

register = template.Library()


@register.filter
def money(value, currency="INR"):
    return format_money(value, currency or "INR")

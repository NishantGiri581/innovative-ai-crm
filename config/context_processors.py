from django.conf import settings

from .branding import BRAND


def branding(request):
    """Expose shared brand identity to every server-rendered page."""
    return {"brand": {**BRAND, "owner_phone": settings.OWNER_SUPPORT_PHONE}}

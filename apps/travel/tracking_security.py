from cryptography.fernet import Fernet, MultiFernet
from django.conf import settings
from django.core.files.uploadhandler import MemoryFileUploadHandler
from django.http import HttpResponse

from apps.accounts.permissions import is_owner

MAX_FILE_BYTES = 4 * 1024 * 1024
MAX_REQUEST_BYTES = MAX_FILE_BYTES + 64 * 1024


class TravelMemoryUploadHandler(MemoryFileUploadHandler):
    def handle_raw_input(self, input_data, META, content_length, boundary, encoding=None):
        # The middleware caps the whole request before the parser uses this handler.
        self.activated = content_length is not None and content_length <= MAX_REQUEST_BYTES


class TravelUploadMiddleware:
    """Use bounded memory-only upload handling before Django's CSRF parses POST."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view, args, kwargs):
        if request.method != "POST" or not getattr(view, "travel_tracking", False):
            return None
        try:
            length = int(request.META.get("CONTENT_LENGTH") or "0")
        except ValueError:
            return HttpResponse(status=400)
        if length < 0 or length > MAX_REQUEST_BYTES:
            return HttpResponse("Travel tracking request is too large.", status=413)
        request.upload_handlers = [TravelMemoryUploadHandler(request)]
        return None


class TravelDataUnavailable(Exception):
    """The dedicated keys are missing or invalid."""


def travel_cipher():
    try:
        return MultiFernet([Fernet(key.strip()) for key in settings.CRM_TRAVEL_DATA_KEYS.split(",")])
    except ValueError:
        raise TravelDataUnavailable from None


def can_access_documents(user):
    return is_owner(user) or user.has_perm("travel.access_travel_documents")

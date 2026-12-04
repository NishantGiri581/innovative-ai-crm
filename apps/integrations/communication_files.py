"""Private, encrypted document storage for internal conversation notes."""

from cryptography.fernet import Fernet, MultiFernet
from django import forms
from django.conf import settings

from apps.travel.tracking_security import MAX_FILE_BYTES, MAX_REQUEST_BYTES

FILE_TYPES = {
    "application/pdf": (".pdf", b"%PDF-"),
    "image/png": (".png", b"\x89PNG\r\n\x1a\n"),
    "image/jpeg": (".jpg", b"\xff\xd8\xff"),
}


class AttachmentUnavailable(Exception):
    pass


def attachment_cipher():
    try:
        return MultiFernet([Fernet(key.strip()) for key in settings.CRM_MESSAGE_ATTACHMENT_KEYS.split(",")])
    except (ValueError, TypeError):
        raise AttachmentUnavailable from None


class NoteForm(forms.Form):
    body = forms.CharField(max_length=4000, widget=forms.Textarea(attrs={"rows": 4}))
    file = forms.FileField(required=False, help_text="PDF, PNG or JPEG up to 4 MiB. Staff access only.")

    def clean_file(self):
        upload = self.cleaned_data.get("file")
        if upload is None:
            return None
        if upload.size > MAX_FILE_BYTES:
            raise forms.ValidationError("The attachment exceeds 4 MiB.")
        file_type = FILE_TYPES.get(upload.content_type)
        if not file_type:
            raise forms.ValidationError("Choose a PDF, PNG or JPEG.")
        suffix, signature = file_type
        extensions = (suffix, ".jpeg") if suffix == ".jpg" else (suffix,)
        if not upload.name.lower().endswith(extensions) or upload.read(len(signature)) != signature:
            raise forms.ValidationError("The attachment contents must match its file type.")
        upload.seek(0)
        return upload


NOTE_REQUEST_LIMIT = MAX_REQUEST_BYTES

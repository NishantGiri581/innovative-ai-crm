"""Authenticated encryption for local queue bodies and provider results."""

import base64
import json
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from django.conf import settings
from django.db.models import JSONField

ENVELOPE = "crm_ciphertext_v1"


class QueueDataUnavailable(ValueError):
    """A queue value could not be read with the configured keys."""


def _derived_key(secret, domain):
    return base64.urlsafe_b64encode(
        HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=None,
            info=f"crm.queue.{domain}.v1".encode(),
        ).derive(secret)
    )


def cipher_for(domain):
    return _cipher(settings.CRM_QUEUE_KEYS, (settings.SECRET_KEY, *settings.SECRET_KEY_FALLBACKS), domain)


@lru_cache(maxsize=12)
def _cipher(configured, secrets, domain):
    try:
        roots = []
        if configured:
            for key in configured.split(","):
                key = key.strip()
                Fernet(key)
                roots.append(base64.urlsafe_b64decode(key))
        roots.extend(secret.encode() for secret in secrets)
        return MultiFernet([Fernet(_derived_key(root, domain)) for root in roots])
    except (ValueError, TypeError):
        raise QueueDataUnavailable("Queue encryption keys are unavailable.") from None


def seal(value, domain):
    encoded = json.dumps(value, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode()
    return {ENVELOPE: cipher_for(domain).encrypt(encoded).decode("ascii")}


def unseal(value, domain):
    try:
        if not isinstance(value, dict) or set(value) != {ENVELOPE}:
            raise QueueDataUnavailable("Queue data is not encrypted.")
        cleartext = cipher_for(domain).decrypt(value[ENVELOPE].encode("ascii"))
        result = json.loads(cleartext)
        if not isinstance(result, dict):
            raise QueueDataUnavailable("Queue data is invalid.")
        return result
    except (InvalidToken, ValueError, TypeError, AttributeError):
        raise QueueDataUnavailable("Queue data could not be authenticated.") from None


class EncryptedQueueJSONField(JSONField):
    """Store only an encrypted JSON envelope. No application code can query private keys."""

    def __init__(self, *args, domain, **kwargs):
        self.domain = domain
        super().__init__(*args, **kwargs)

    def deconstruct(self):
        name, path, args, kwargs = super().deconstruct()
        kwargs["domain"] = self.domain
        return name, path, args, kwargs

    def from_db_value(self, value, expression, connection):
        value = super().from_db_value(value, expression, connection)
        return None if value is None else unseal(value, self.domain)

    def get_db_prep_value(self, value, connection, prepared=False):
        if not hasattr(value, "as_sql") and value is not None:
            value = seal(value, self.domain)
        return super().get_db_prep_value(value, connection, prepared)

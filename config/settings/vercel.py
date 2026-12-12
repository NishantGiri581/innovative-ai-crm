"""Hosted demo on Vercel (serverless) with a managed PostgreSQL database such as Neon.

The supported customer install remains the on-premise server (see docs/installation.md).
"""

import os
from urllib.parse import parse_qs, unquote, urlsplit

from config.env import env, env_bool, env_list


def _database_from_url():
    """Fill the DATABASE_* variables that base settings require from a single DATABASE_URL."""
    url = urlsplit(os.environ.get("DATABASE_URL", ""))
    if not url.hostname:
        return
    values = {
        "DATABASE_NAME": unquote(url.path.lstrip("/")),
        "DATABASE_USER": unquote(url.username or ""),
        "DATABASE_PASSWORD": unquote(url.password or ""),
        "DATABASE_HOST": url.hostname,
        "DATABASE_PORT": str(url.port or 5432),
        "DATABASE_SSLMODE": parse_qs(url.query).get("sslmode", ["require"])[0],
    }
    for name, value in values.items():
        os.environ.setdefault(name, value)


_database_from_url()

from .base import *  # noqa: E402, F403

DEBUG = False

# Vercel supplies these host names without a scheme. Add a custom domain through DJANGO_ALLOWED_HOSTS.
ALLOWED_HOSTS = [
    host
    for host in (
        os.environ.get("VERCEL_URL"),
        os.environ.get("VERCEL_BRANCH_URL"),
        os.environ.get("VERCEL_PROJECT_PRODUCTION_URL"),
        *env_list("DJANGO_ALLOWED_HOSTS"),
    )
    if host
]
CSRF_TRUSTED_ORIGINS = [f"https://{host}" for host in ALLOWED_HOSTS]

# Vercel terminates TLS and overwrites the forwarding headers, so they can be trusted.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
CRM_TRUST_X_FORWARDED_FOR = True
SECURE_SSL_REDIRECT = env_bool("DJANGO_SECURE_SSL_REDIRECT", True)
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_HSTS_SECONDS = 60 * 60

# Short-lived function instances behind a transaction-mode connection pooler.
DATABASES["default"].update(  # noqa: F405
    CONN_MAX_AGE=0,
    DISABLE_SERVER_SIDE_CURSORS=True,
    OPTIONS={"connect_timeout": 10, "sslmode": env("DATABASE_SSLMODE", "require")},
)

STATIC_ROOT = BASE_DIR / "staticfiles"  # noqa: F405
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.ManifestStaticFilesStorage"},
}

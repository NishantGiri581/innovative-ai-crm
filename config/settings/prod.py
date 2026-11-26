"""Production settings for Ubuntu LTS behind Caddy (HTTPS on the office LAN)."""

from pathlib import Path

from config.env import env, env_bool, env_int, env_list

from .base import *  # noqa: F403

DEBUG = False
ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS")
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")

# Caddy terminates TLS and forwards X-Forwarded-Proto.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = env_bool("DJANGO_SECURE_SSL_REDIRECT", True)
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_HSTS_SECONDS = env_int("DJANGO_SECURE_HSTS_SECONDS", 0)
SECURE_HSTS_INCLUDE_SUBDOMAINS = False
SECURE_HSTS_PRELOAD = False

# One static folder per release (<base>/<release folder name>, e.g. /var/lib/innovative-crm-static/0.7.1):
# the manifest always matches the running code, also right after a rollback. DJANGO_STATIC_ROOT overrides.
STATIC_ROOT = env(
    "DJANGO_STATIC_ROOT",
    str(Path(env("DJANGO_STATIC_BASE", "/var/lib/innovative-crm-static")) / BASE_DIR.name),  # noqa: F405
)
# Behind the bundled Caddy (Gunicorn bound to 127.0.0.1 only), the proxy's X-Forwarded-For is trustworthy.
CRM_TRUST_X_FORWARDED_FOR = env_bool("CRM_TRUST_X_FORWARDED_FOR", True)
# Local health checks (upgrade/smoke scripts on the server itself) may use plain HTTP.
SECURE_REDIRECT_EXEMPT = [r"^healthz$"]

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.ManifestStaticFilesStorage"},
}

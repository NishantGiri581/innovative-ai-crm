"""Shared settings for all environments."""

from pathlib import Path

from config.env import env, env_bool, env_int, env_list, load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent.parent
load_dotenv(BASE_DIR / ".env")

SECRET_KEY = env("DJANGO_SECRET_KEY")
SECRET_KEY_FALLBACKS = env_list("DJANGO_SECRET_KEY_FALLBACKS")
DEBUG = False
ALLOWED_HOSTS: list[str] = []

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.postgres",
    "apps.organizations",
    "apps.accounts",
    "apps.audit",
    "apps.customers",
    "apps.leads",
    "apps.travel",
    "apps.followups",
    "apps.sales",
    "apps.reports",
    "apps.imports",
    "apps.assistant",
    "apps.integrations",
    "apps.marketing",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "apps.travel.tracking_security.TravelUploadMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "apps.accounts.middleware.ForcePasswordChangeMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "apps.organizations.context_processors.business",
                "config.context_processors.branding",
            ],
        },
    },
]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": env("DATABASE_NAME"),
        "USER": env("DATABASE_USER"),
        "PASSWORD": env("DATABASE_PASSWORD"),
        "HOST": env("DATABASE_HOST", "localhost"),
        "PORT": env("DATABASE_PORT", "5432"),
        "CONN_MAX_AGE": env_int("DATABASE_CONN_MAX_AGE", 60),
        "CONN_HEALTH_CHECKS": True,
        "OPTIONS": {"connect_timeout": 5},
    }
}

AUTH_USER_MODEL = "accounts.User"
LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "accounts:login"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 10}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# Sessions: server-side, HTTP-only cookies; 12-hour working day.
SESSION_ENGINE = "django.contrib.sessions.backends.db"
SESSION_COOKIE_AGE = 60 * 60 * 12
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_HTTPONLY = True
CSRF_COOKIE_SAMESITE = "Lax"
X_FRAME_OPTIONS = "DENY"
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"

# Dedicated Fernet keys, newest first. Blank disables sensitive writes and reads.
CRM_TRAVEL_DATA_KEYS = env("CRM_TRAVEL_DATA_KEYS", "")
CRM_VOUCHER_FONT = env("CRM_VOUCHER_FONT", "")

# Zoho Books India. Credentials are only read from the service environment.
ZOHO_BOOKS_ENABLED = env_bool("ZOHO_BOOKS_ENABLED", False)
ZOHO_BOOKS_CLIENT_ID = env("ZOHO_BOOKS_CLIENT_ID", "")
ZOHO_BOOKS_CLIENT_SECRET = env("ZOHO_BOOKS_CLIENT_SECRET", "")
ZOHO_BOOKS_REFRESH_TOKEN = env("ZOHO_BOOKS_REFRESH_TOKEN", "")
ZOHO_BOOKS_ORGANIZATION_ID = env("ZOHO_BOOKS_ORGANIZATION_ID", "")

# Login throttling (apps.accounts.throttle)
CRM_LOGIN_MAX_FAILURES_PER_USERNAME = env_int("CRM_LOGIN_MAX_FAILURES_PER_USERNAME", 5)
# Raised only on a dedicated load-test install, where every simulated user logs in from one IP.
CRM_LOGIN_MAX_FAILURES_PER_IP = env_int("CRM_LOGIN_MAX_FAILURES_PER_IP", 30)
CRM_LOGIN_LOCKOUT_SECONDS = 15 * 60
CRM_TRUST_X_FORWARDED_FOR = env_bool("CRM_TRUST_X_FORWARDED_FOR", False)

# Self-service password reset (apps.accounts): no SMS/WhatsApp gateway is configured, so the
# OTP is shown in-app to the owner, who relays it to staff by phone.
OWNER_SUPPORT_PHONE = env("OWNER_SUPPORT_PHONE", "+91 88518 88818")

# Public website enquiry form rate limiting (apps.integrations)
CRM_PUBLIC_INTAKE_MAX_PER_IP = env_int("CRM_PUBLIC_INTAKE_MAX_PER_IP", 10)
CRM_PUBLIC_INTAKE_WINDOW_SECONDS = env_int("CRM_PUBLIC_INTAKE_WINDOW_SECONDS", 600)
INBOUND_WEBSITE_SECRET = env("INBOUND_WEBSITE_SECRET", "")
INBOUND_EMAIL_SECRET = env("INBOUND_EMAIL_SECRET", "")
INBOUND_TELEGRAM_SECRET = env("INBOUND_TELEGRAM_SECRET", "")
INBOUND_GOOGLE_SECRET = env("INBOUND_GOOGLE_SECRET", "")
INBOUND_TELEPHONY_SECRET = env("INBOUND_TELEPHONY_SECRET", "")
CRM_MESSAGE_ATTACHMENT_KEYS = env("CRM_MESSAGE_ATTACHMENT_KEYS", "")
CRM_MARKETING_ASSISTANT_ENABLED = env_bool("CRM_MARKETING_ASSISTANT_ENABLED", False)
CRM_QUEUE_KEYS = env("CRM_QUEUE_KEYS", "")
CRM_WEBHOOK_REQUESTS_PER_MINUTE = env_int("CRM_WEBHOOK_REQUESTS_PER_MINUTE", 120)
CRM_OLLAMA_ENABLED = env_bool("CRM_OLLAMA_ENABLED", False)
CRM_OLLAMA_MODEL = env("CRM_OLLAMA_MODEL", "")

# WhatsApp Business (Meta Cloud API). Blank = not configured: the adapter refuses to send instead
# of guessing, and the webhook refuses verification. Never set these anywhere but crm.env (never
# in code, never in git). See docs/installation.md.
WHATSAPP_ACCESS_TOKEN = env("WHATSAPP_ACCESS_TOKEN", "")
WHATSAPP_PHONE_NUMBER_ID = env("WHATSAPP_PHONE_NUMBER_ID", "")
WHATSAPP_APP_SECRET = env("WHATSAPP_APP_SECRET", "")
WHATSAPP_VERIFY_TOKEN = env("WHATSAPP_VERIFY_TOKEN", "")
WHATSAPP_API_VERSION = env("WHATSAPP_API_VERSION", "v21.0")

# Email (apps.integrations, Django's own SMTP backend — django.core.mail, no new dependency).
# Blank EMAIL_HOST_USER/PASSWORD = not configured: the adapter refuses to send instead of trying
# anonymous SMTP to localhost:25 and failing confusingly.
EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
EMAIL_HOST = env("EMAIL_HOST", "")
EMAIL_PORT = env_int("EMAIL_PORT", 587)
EMAIL_HOST_USER = env("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = env_bool("EMAIL_USE_TLS", True)
EMAIL_USE_SSL = env_bool("EMAIL_USE_SSL", False)
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", "")

# Facebook/Instagram Lead Ads (Meta Graph API — the same Graph host as WhatsApp above, usually a
# *different* Meta App, hence separate settings rather than reusing WHATSAPP_*).
META_APP_SECRET = env("META_APP_SECRET", "")
META_VERIFY_TOKEN = env("META_VERIFY_TOKEN", "")
META_PAGE_ACCESS_TOKEN = env("META_PAGE_ACCESS_TOKEN", "")
META_API_VERSION = env("META_API_VERSION", "v21.0")

# Google Calendar. GOOGLE_REFRESH_TOKEN is obtained once, manually, through Google's OAuth consent
# flow for the calendar scope (https://www.googleapis.com/auth/calendar) — this project has no
# web-based OAuth flow of its own; see docs/installation.md for the one-time steps.
GOOGLE_CLIENT_ID = env("GOOGLE_CLIENT_ID", "")
GOOGLE_CLIENT_SECRET = env("GOOGLE_CLIENT_SECRET", "")
GOOGLE_REFRESH_TOKEN = env("GOOGLE_REFRESH_TOKEN", "")
GOOGLE_CALENDAR_ID = env("GOOGLE_CALENDAR_ID", "primary")

# Razorpay (payment links; no card data ever touches this server — Razorpay's own hosted page
# collects it). Explicitly disabled unless the owner enables it and supplies every credential.
RAZORPAY_ENABLED = env_bool("RAZORPAY_ENABLED", False)
RAZORPAY_KEY_ID = env("RAZORPAY_KEY_ID", "")
RAZORPAY_KEY_SECRET = env("RAZORPAY_KEY_SECRET", "")
RAZORPAY_WEBHOOK_SECRET = env("RAZORPAY_WEBHOOK_SECRET", "")

# Phone numbers without a leading + are treated as national numbers of this country.
# v1 supports India (+91, 10-digit national numbers).
CRM_DEFAULT_COUNTRY_CODE = "91"

# seed_demo is allowed only with DEBUG, or on a dedicated demo install with this flag.
CRM_ALLOW_DEMO_SEED = env_bool("CRM_ALLOW_DEMO_SEED", False)

LANGUAGE_CODE = "en-in"
TIME_ZONE = env("CRM_TIME_ZONE", "Asia/Kolkata")
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"plain": {"format": "%(asctime)s %(levelname)s %(name)s %(message)s"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "plain"}},
    "root": {"handlers": ["console"], "level": "INFO"},
    "loggers": {
        # Request bodies and POST data are never logged by these loggers.
        "django.request": {"level": "WARNING"},
        "django.security": {"level": "WARNING"},
    },
}

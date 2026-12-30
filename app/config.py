"""All environment variables and global configuration.

Backed by ``pydantic-settings`` so every variable the app reads is declared in
one place and typed. ``config`` keeps the attribute names it has always had, so
call sites did not change.

Two deliberate choices:

- **``.env.local`` is loaded by ``load_dotenv(override=True)``, not by
  pydantic's ``env_file``.** pydantic-settings gives real environment variables
  priority over the file; this codebase has always done the opposite. Keeping
  the explicit call preserves that precedence.
- **Settings are built lazily and every field is optional.** Values are read
  when a feature needs them, not at import. An instance with no R2 or Wallet
  credentials still boots and serves everything else, and the test suite can
  import the app before the database container exists. Accessors raise a clear
  error when something genuinely required is missing.
"""

import os
from functools import lru_cache
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
from fastapi_clerk_auth import ClerkConfig, ClerkHTTPBearer
from pydantic_settings import BaseSettings, SettingsConfigDict

if os.getenv("ENV") != "testing":
    load_dotenv(".env.local", override=True)

# Semesters are no longer configured here - they live in the `semesters` table, see app/DB/semesters.py

ATTENDANCE_EARLY_HOURS_THRESHOLD = 6

CLUB_EMAIL_THRESHOLD = 500

EMAIL_THRESHOLDS: dict[str, int] = {"info@kerneltics.com": 2000, "gdg.qu1@gmail.com": 500}


class MissingSettingError(RuntimeError):
    """A feature was used without the environment variable it needs."""

    def __init__(self, name: str):
        super().__init__(f"⚠️ Environment variable '{name}' is not set.")


class Settings(BaseSettings):
    """Every environment variable the application reads.

    All optional at load time; see the module docstring.
    """

    model_config = SettingsConfigDict(case_sensitive=True, extra="ignore")

    ENV: str = "Production"
    LOG_LEVEL: str = "INFO"
    SENTRY_DSN: Optional[str] = None

    DATABASE_URL: Optional[str] = None
    CLERK_JWKS_URL: Optional[str] = None
    # The Clerk Backend API (app/services/clerk_api.py): the member app's
    # onboarding and account deletion. The scripts in scripts/ read it too.
    CLERK_SECRET_KEY: Optional[str] = None
    # Sign in with Apple (app/services/apple_signin.py): when a member deletes
    # their account in the app, the backend revokes the app's Apple tokens with
    # the authorization code the app sends. The key is a Sign in with Apple
    # key (.p8) of APPLE_TEAM_ID's account; the team id is APPLE_TEAM_ID below.
    # Key id or key unset: revocation is skipped and the deletion goes ahead.
    APPLE_SIGNIN_KEY_ID: Optional[str] = None
    APPLE_SIGNIN_PRIVATE_KEY: Optional[str] = None
    APPLE_SIGNIN_PRIVATE_KEY_PATH: Optional[str] = None
    APPLE_SIGNIN_CLIENT_ID: str = "com.gdgq.app"
    JWT_SECRET: Optional[str] = None
    # The member card QR's signature (app/services/card_qr.py). Unset: cards
    # carry the unsigned /p/ link and staff scans are not checked.
    CARD_QR_SECRET: Optional[str] = None
    # Staff card scans refuse a QR without a valid signature. Turn on only once
    # members have re-added their Wallet passes (docs/CARD_QR.md).
    ATTENDANCE_REQUIRE_CARD_SIGNATURE: bool = False

    GOOGLE_CLIENT_ID: Optional[str] = None
    GOOGLE_CLIENT_SECRET: Optional[str] = None
    GOOGLE_REFRESH_TOKEN: Optional[str] = None
    GOOGLE_TOKEN_ENCRYPTION_KEY: Optional[str] = None
    GOOGLE_FORMS_OAUTH_REDIRECT_URI: Optional[str] = None
    GOOGLE_CALENDAR_ID: Optional[str] = None
    APP_TIMEZONE: Optional[str] = None
    TEMPLATE_FORM_FILE_ID: Optional[str] = None
    GOOGLE_FORMS_TOPIC_NAME: Optional[str] = None
    GOOGLE_ALLOWED_EMAIL_DOMAINS: str = "gmail.com,googlemail.com"

    MEMBER_APP_URL: Optional[str] = None
    MEMBER_APP_REVALIDATE_SECRET: Optional[str] = None
    SES_FROM_ADDRESS: Optional[str] = None
    SES_SENDER_ADDRESS: Optional[str] = None
    AWS_REGION: str = "us-east-1"
    SES_ACCESS_KEY_ID: Optional[str] = None
    SES_SECRET_ACCESS_KEY: Optional[str] = None
    APP_PASSWORD_KERNELTICS: Optional[str] = None
    APP_PASSWORD_GDG_QASSIM: Optional[str] = None

    # Events pipeline.
    ADMIN_APP_URL: str = "https://admin.gdg-q.com"
    # Design's Notion board (app/services/pipeline_notion.py). Both unset: no card is written, nothing retries.
    NOTION_TOKEN: Optional[str] = None
    NOTION_DESIGN_DATABASE_ID: Optional[str] = None
    # The team's Google Calendar (app/services/pipeline_calendar.py), written as
    # the account that can edit it, through an OAuth client of its own that is
    # published (in production), so its refresh token does not expire after 7
    # days like the club's testing client's. Token minted with
    # `scripts/setup_google_oauth.py --calendar`. The client falls back to
    # GOOGLE_CLIENT_ID/SECRET. Id or token unset: no entry is written, nothing retries.
    GOOGLE_CALENDAR_ID: Optional[str] = None
    GOOGLE_CALENDAR_REFRESH_TOKEN: Optional[str] = None
    GOOGLE_CALENDAR_CLIENT_ID: Optional[str] = None
    GOOGLE_CALENDAR_CLIENT_SECRET: Optional[str] = None
    # Google Meet links for online events (app/services/google_meet.py): the
    # club's meetings account and the events calendar it owns, as the club's
    # Telegram meetings bot uses them. Not the Forms account, not the team's
    # calendar above. Any of the four unset: the "generate a link" button is hidden.
    GOOGLE_MEET_CLIENT_ID: Optional[str] = None
    GOOGLE_MEET_CLIENT_SECRET: Optional[str] = None
    GOOGLE_MEET_REFRESH_TOKEN: Optional[str] = None
    GOOGLE_MEET_CALENDAR_ID: Optional[str] = None

    # Staging and development. Comma-separated developer addresses that get the
    # emails nobody clicked for (app/services/email_redirect.py).
    EMAIL_REDIRECT_FALLBACK: str = ""

    R2_ACCOUNT_ID: Optional[str] = None
    R2_ACCESS_KEY_ID: Optional[str] = None
    R2_SECRET_ACCESS_KEY: Optional[str] = None
    R2_BUCKET_NAME: Optional[str] = None
    R2_PUBLIC_URL: Optional[str] = None

    # Reading a project's README from GitHub (app/services/project_github.py).
    # Unset: GitHub allows 60 requests an hour from this server instead of 5000.
    GITHUB_TOKEN: Optional[str] = None

    # ------------------------------------------------------------------
    # Wallet
    #
    # TODO: remove the hardcoded fallbacks below.
    #
    # APPLE_TEAM_ID, APPLE_PASS_TYPE_ID and GOOGLE_WALLET_ISSUER_ID default to
    # this club's real production identifiers. They were inlined in
    # app/wallet_signer.py before this module existed and are reproduced here
    # unchanged so that porting the settings did not also change behaviour.
    #
    # Why they should go: a deployment that forgets these variables does not
    # fail - it silently signs passes with production identity. That is the
    # wrong failure mode for a signing credential, and it means staging can
    # issue passes indistinguishable from production ones. They are also
    # organisation identifiers sitting in a public-ish repository.
    #
    # What removing them requires: confirm the values are set in Infisical for
    # every environment that issues wallet passes (prod at minimum), then drop
    # the defaults here and let the accessors raise. Wallet passes are exercised
    # by app/routers/wallet.py and tests/test_google_wallet_signer.py, which
    # sets its own values via monkeypatch and is unaffected either way.
    # ------------------------------------------------------------------
    APPLE_TEAM_ID: str = "7NN7W24VXR"
    APPLE_PASS_TYPE_ID: str = "pass.pass.com.gdg-q.wallet"
    APPLE_P12_BASE64: Optional[str] = None
    APPLE_P12_PASSWORD: Optional[str] = None
    APPLE_P12_PATH: Optional[str] = None
    APPLE_WWDR_BASE64: Optional[str] = None
    APPLE_WWDR_PATH: Optional[str] = None
    # Apple Wallet pass updates: Apple's PassKit web service at /wallet/apple/v1
    # (app/services/wallet_updates.py, docs/WALLET.md). The URL is baked into
    # every member pass issued while it is set; the secret makes each pass's
    # authenticationToken. Either unset: off - passes are what they were before,
    # and the web service routes answer 404.
    APPLE_PASS_WEB_SERVICE_URL: Optional[str] = None
    APPLE_PASS_AUTH_SECRET: Optional[str] = None
    GOOGLE_WALLET_ISSUER_ID: str = "BCR2DN6DTK643EAC"
    GOOGLE_WALLET_CLASS_ID: str = ""
    GOOGLE_WALLET_SERVICE_ACCOUNT_EMAIL: str = ""
    GOOGLE_WALLET_PRIVATE_KEY: str = ""

    # ------------------------------------------------------------------
    # Member app push notifications (app/services/push/, docs/PUSH.md).
    # Sent straight to Apple's APNs with a token-based (.p8) auth key; the
    # team id is APPLE_TEAM_ID above. Key id and key unset: push is off -
    # devices and switches are still stored, nothing is queued or sent.
    # ------------------------------------------------------------------
    APNS_KEY_ID: Optional[str] = None
    APNS_PRIVATE_KEY: Optional[str] = None
    APNS_PRIVATE_KEY_PATH: Optional[str] = None
    APNS_TOPIC: str = "com.gdgq.app"
    APNS_ENVIRONMENT: str = "production"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """The process-wide settings. Built on first use, not at import."""
    return Settings()


def reload_settings() -> None:
    """Drop the cache so the next read picks up changed environment variables.

    Only useful in tests; nothing in the running app changes its environment.
    """
    get_settings.cache_clear()


@lru_cache(maxsize=2)
def _clerk_bearer(auto_error: bool) -> ClerkHTTPBearer:
    """One bearer per mode, shared process-wide.

    Each ClerkHTTPBearer builds its own JWKS client, so returning a fresh one on
    every property access meant five of them - one per guard - each fetching and
    caching Clerk's signing keys separately.
    """
    return ClerkHTTPBearer(config=ClerkConfig(jwks_url=env_or_except("CLERK_JWKS_URL")), auto_error=auto_error)


class Config:
    """Facade over :class:`Settings` preserving the original attribute names."""

    @property
    def is_dev(self) -> bool:
        return get_settings().ENV.lower() == "development"

    @property
    def ENV(self) -> str:
        """`production`, `staging`, `development` or `testing`."""
        return get_settings().ENV.lower()

    @property
    def redirects_email(self) -> bool:
        """Staging and local dev run on copies of prod, real addresses included."""
        return self.ENV in ("staging", "development")

    @property
    def EMAIL_REDIRECT_FALLBACK(self) -> list[str]:
        return [email.strip() for email in get_settings().EMAIL_REDIRECT_FALLBACK.split(",") if email.strip()]

    @property
    def DATABASE_URL(self) -> str:
        return env_or_except("DATABASE_URL")

    @property
    def CLERK_SECRET_KEY(self) -> str:
        return env_or_except("CLERK_SECRET_KEY")

    @property
    def APPLE_SIGNIN_KEY_ID(self) -> Optional[str]:
        return (get_settings().APPLE_SIGNIN_KEY_ID or "").strip() or None

    @property
    def APPLE_SIGNIN_CLIENT_ID(self) -> str:
        return (get_settings().APPLE_SIGNIN_CLIENT_ID or "").strip() or "com.gdgq.app"

    @property
    def APPLE_SIGNIN_PRIVATE_KEY(self) -> Optional[str]:
        """The Sign in with Apple key's PEM text, from ``APPLE_SIGNIN_PRIVATE_KEY`` or the file at ``..._PATH``.

        Never logged. A value pasted with literal ``\\n`` for newlines (one-line
        secret stores) is read as if it had real ones.
        """
        settings = get_settings()
        if settings.APPLE_SIGNIN_PRIVATE_KEY:
            return settings.APPLE_SIGNIN_PRIVATE_KEY.replace("\\n", "\n").strip() or None
        if settings.APPLE_SIGNIN_PRIVATE_KEY_PATH:
            try:
                return Path(settings.APPLE_SIGNIN_PRIVATE_KEY_PATH).expanduser().read_text().strip() or None
            except OSError:
                return None
        return None

    @property
    def CARD_QR_SECRET(self) -> Optional[str]:
        return get_settings().CARD_QR_SECRET or None

    @property
    def ATTENDANCE_REQUIRE_CARD_SIGNATURE(self) -> bool:
        return get_settings().ATTENDANCE_REQUIRE_CARD_SIGNATURE

    @property
    def CLERK_GUARD(self):
        return _clerk_bearer(auto_error=True)

    @property
    def CLERK_GUARD_optional(self):
        return _clerk_bearer(auto_error=False)

    @property
    def SES_FROM_ADDRESS(self) -> str:
        return env_or_except("SES_FROM_ADDRESS")

    @property
    def SES_SENDER_ADDRESS(self) -> str:
        """Verified SES From header address; falls back to SES_FROM_ADDRESS when unset."""
        configured = (get_settings().SES_SENDER_ADDRESS or "").strip()
        if configured:
            return configured
        return self.SES_FROM_ADDRESS

    @property
    def AWS_REGION(self) -> str:
        return get_settings().AWS_REGION or "us-east-1"

    @property
    def SES_ACCESS_KEY_ID(self) -> str:
        return env_or_except("SES_ACCESS_KEY_ID")

    @property
    def SES_SECRET_ACCESS_KEY(self) -> str:
        return env_or_except("SES_SECRET_ACCESS_KEY")

    @property
    def APP_PASSWORD_KERNELTICS(self) -> str:
        return env_or_except("APP_PASSWORD_KERNELTICS")

    @property
    def APP_PASSWORD_GDG_QASSIM(self) -> str:
        return env_or_except("APP_PASSWORD_GDG_QASSIM")

    @property
    def CLUB_EMAIL_THRESHOLD(self) -> int:
        return CLUB_EMAIL_THRESHOLD

    @property
    def EMAIL_THRESHOLDS(self) -> dict[str, int]:
        return EMAIL_THRESHOLDS

    @property
    def ATTENDANCE_EARLY_HOURS_THRESHOLD(self) -> int:
        return ATTENDANCE_EARLY_HOURS_THRESHOLD

    @property
    def GOOGLE_CLIENT_ID(self) -> str:
        return env_or_except("GOOGLE_CLIENT_ID")

    @property
    def GOOGLE_CLIENT_SECRET(self) -> str:
        return env_or_except("GOOGLE_CLIENT_SECRET")

    @property
    def GOOGLE_REFRESH_TOKEN(self) -> str:
        return env_or_except("GOOGLE_REFRESH_TOKEN")

    @property
    def GOOGLE_TOKEN_ENCRYPTION_KEY(self) -> Optional[str]:
        """Encrypts OAuth refresh tokens stored in MySQL and signs OAuth state tokens. Never logged."""
        return (get_settings().GOOGLE_TOKEN_ENCRYPTION_KEY or "").strip() or None

    @property
    def GOOGLE_FORMS_OAUTH_REDIRECT_URI(self) -> str:
        """OAuth redirect URI for the Admin Settings Google Forms reconnect flow."""
        configured = (get_settings().GOOGLE_FORMS_OAUTH_REDIRECT_URI or "").strip()
        if configured:
            return configured
        return f"{self.ADMIN_APP_URL}/settings/google-forms/callback"

    @property
    def APP_TIMEZONE(self) -> str:
        return env_or_except("APP_TIMEZONE", default="Asia/Riyadh")

    @property
    def TEMPLATE_FORM_FILE_ID(self) -> str:
        return env_or_except("TEMPLATE_FORM_FILE_ID")

    @property
    def GOOGLE_FORMS_TOPIC_NAME(self) -> str:
        return env_or_except("GOOGLE_FORMS_TOPIC_NAME")

    @property
    def ADMIN_APP_URL(self) -> str:
        return get_settings().ADMIN_APP_URL.rstrip("/")

    @property
    def NOTION_TOKEN(self) -> Optional[str]:
        return get_settings().NOTION_TOKEN

    @property
    def NOTION_DESIGN_DATABASE_ID(self) -> Optional[str]:
        return get_settings().NOTION_DESIGN_DATABASE_ID

    @property
    def notion_enabled(self) -> bool:
        """Design's Notion board is written only when both its settings are set."""
        return bool(get_settings().NOTION_TOKEN and get_settings().NOTION_DESIGN_DATABASE_ID)

    @property
    def GOOGLE_CALENDAR_ID(self) -> Optional[str]:
        return get_settings().GOOGLE_CALENDAR_ID

    @property
    def GOOGLE_CALENDAR_REFRESH_TOKEN(self) -> Optional[str]:
        return get_settings().GOOGLE_CALENDAR_REFRESH_TOKEN

    @property
    def GOOGLE_CALENDAR_CLIENT_ID(self) -> str:
        return get_settings().GOOGLE_CALENDAR_CLIENT_ID or self.GOOGLE_CLIENT_ID

    @property
    def GOOGLE_CALENDAR_CLIENT_SECRET(self) -> str:
        return get_settings().GOOGLE_CALENDAR_CLIENT_SECRET or self.GOOGLE_CLIENT_SECRET

    @property
    def calendar_enabled(self) -> bool:
        """The team's Google Calendar is written only when its id and its account's token are set."""
        return bool(get_settings().GOOGLE_CALENDAR_ID and get_settings().GOOGLE_CALENDAR_REFRESH_TOKEN)

    @property
    def GOOGLE_MEET_CLIENT_ID(self) -> str:
        return env_or_except("GOOGLE_MEET_CLIENT_ID")

    @property
    def GOOGLE_MEET_CLIENT_SECRET(self) -> str:
        return env_or_except("GOOGLE_MEET_CLIENT_SECRET")

    @property
    def GOOGLE_MEET_REFRESH_TOKEN(self) -> str:
        return env_or_except("GOOGLE_MEET_REFRESH_TOKEN")

    @property
    def GOOGLE_MEET_CALENDAR_ID(self) -> str:
        return env_or_except("GOOGLE_MEET_CALENDAR_ID")

    @property
    def meet_enabled(self) -> bool:
        """Meet links are generated only when the meetings account and its calendar are all set."""
        settings = get_settings()
        return bool(
            settings.GOOGLE_MEET_CLIENT_ID
            and settings.GOOGLE_MEET_CLIENT_SECRET
            and settings.GOOGLE_MEET_REFRESH_TOKEN
            and settings.GOOGLE_MEET_CALENDAR_ID
        )

    @property
    def GOOGLE_ALLOWED_EMAIL_DOMAINS(self) -> list[str]:
        return [
            domain.strip().lower()
            for domain in get_settings().GOOGLE_ALLOWED_EMAIL_DOMAINS.split(",")
            if domain.strip()
        ]

    @property
    def JWT_SECRET(self) -> str:
        return env_or_except("JWT_SECRET")

    @property
    def MEMBER_APP_URL(self) -> str:
        return env_or_except("MEMBER_APP_URL")

    @property
    def MEMBER_APP_REVALIDATE_SECRET(self) -> str:
        return env_or_except("MEMBER_APP_REVALIDATE_SECRET")

    @property
    def R2_ACCOUNT_ID(self) -> str:
        return env_or_except("R2_ACCOUNT_ID")

    @property
    def R2_ACCESS_KEY_ID(self) -> str:
        return env_or_except("R2_ACCESS_KEY_ID")

    @property
    def R2_SECRET_ACCESS_KEY(self) -> str:
        return env_or_except("R2_SECRET_ACCESS_KEY")

    @property
    def R2_BUCKET_NAME(self) -> str:
        return env_or_except("R2_BUCKET_NAME")

    @property
    def R2_PUBLIC_URL(self) -> str:
        return env_or_except("R2_PUBLIC_URL")

    @property
    def GITHUB_TOKEN(self) -> Optional[str]:
        return get_settings().GITHUB_TOKEN

    @property
    def SENTRY_DSN(self) -> Optional[str]:
        return get_settings().SENTRY_DSN

    @property
    def LOG_LEVEL(self) -> str:
        return get_settings().LOG_LEVEL

    # ---- wallet ----

    @property
    def APPLE_TEAM_ID(self) -> str:
        return get_settings().APPLE_TEAM_ID

    @property
    def APPLE_PASS_TYPE_ID(self) -> str:
        return get_settings().APPLE_PASS_TYPE_ID

    @property
    def APPLE_P12_BASE64(self) -> Optional[str]:
        return get_settings().APPLE_P12_BASE64

    @property
    def APPLE_P12_PASSWORD(self) -> Optional[str]:
        return get_settings().APPLE_P12_PASSWORD

    @property
    def APPLE_P12_PATH(self) -> Optional[str]:
        return get_settings().APPLE_P12_PATH

    @property
    def APPLE_WWDR_BASE64(self) -> Optional[str]:
        return get_settings().APPLE_WWDR_BASE64

    @property
    def APPLE_WWDR_PATH(self) -> Optional[str]:
        return get_settings().APPLE_WWDR_PATH

    @property
    def APPLE_PASS_WEB_SERVICE_URL(self) -> Optional[str]:
        """The pass web service's base URL, without a trailing slash (Wallet appends ``/v1/...``)."""
        return (get_settings().APPLE_PASS_WEB_SERVICE_URL or "").strip().rstrip("/") or None

    @property
    def APPLE_PASS_AUTH_SECRET(self) -> Optional[str]:
        """Signs each member pass's authenticationToken. Never logged."""
        return get_settings().APPLE_PASS_AUTH_SECRET or None

    @property
    def apple_pass_updates_enabled(self) -> bool:
        """Member passes are updatable (and the web service answers) only when its URL and secret are both set."""
        return bool(self.APPLE_PASS_WEB_SERVICE_URL and self.APPLE_PASS_AUTH_SECRET)

    @property
    def GOOGLE_WALLET_ISSUER_ID(self) -> str:
        return get_settings().GOOGLE_WALLET_ISSUER_ID

    @property
    def GOOGLE_WALLET_CLASS_ID(self) -> str:
        return get_settings().GOOGLE_WALLET_CLASS_ID

    @property
    def GOOGLE_WALLET_SERVICE_ACCOUNT_EMAIL(self) -> str:
        return get_settings().GOOGLE_WALLET_SERVICE_ACCOUNT_EMAIL

    @property
    def GOOGLE_WALLET_PRIVATE_KEY(self) -> str:
        return get_settings().GOOGLE_WALLET_PRIVATE_KEY

    # ---- push notifications ----

    @property
    def APNS_KEY_ID(self) -> Optional[str]:
        return get_settings().APNS_KEY_ID or None

    @property
    def APNS_TOPIC(self) -> str:
        return get_settings().APNS_TOPIC or "com.gdgq.app"

    @property
    def APNS_ENVIRONMENT(self) -> str:
        """``production`` (api.push.apple.com) or ``sandbox``; anything else counts as production."""
        return "sandbox" if (get_settings().APNS_ENVIRONMENT or "").strip().lower() == "sandbox" else "production"

    @property
    def APNS_PRIVATE_KEY(self) -> Optional[str]:
        """The .p8 key's PEM text, from ``APNS_PRIVATE_KEY`` or the file at ``APNS_PRIVATE_KEY_PATH``.

        Never logged. A value pasted with literal ``\\n`` for newlines (one-line
        secret stores) is read as if it had real ones.
        """
        settings = get_settings()
        if settings.APNS_PRIVATE_KEY:
            return settings.APNS_PRIVATE_KEY.replace("\\n", "\n").strip()
        if settings.APNS_PRIVATE_KEY_PATH:
            try:
                return Path(settings.APNS_PRIVATE_KEY_PATH).expanduser().read_text().strip() or None
            except OSError:
                return None
        return None

    @property
    def push_enabled(self) -> bool:
        """Push notifications are queued and sent only when the APNs key id and key are both set."""
        settings = get_settings()
        return bool(settings.APNS_KEY_ID and (settings.APNS_PRIVATE_KEY or settings.APNS_PRIVATE_KEY_PATH))


def env_or_except(key: str, default: Optional[str] = None) -> str:
    """Read a setting, raising if it is unset and no default is given.

    Reads through :class:`Settings` rather than ``os.environ`` so every variable
    stays declared in one place.
    """
    value = getattr(get_settings(), key, None)
    if value is None or value == "":
        if default is not None:
            return default
        raise MissingSettingError(key)
    return str(value)


config = Config()

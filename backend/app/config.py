import os
from typing import Literal

from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)


# Optional YAML config file. Path is overridable via env so ops can point at
# /etc/haputele/config.yaml (or anywhere mounted into the container) without
# a code change. Missing file is fine — the source just contributes nothing
# and we fall back to .env / env vars / defaults.
_CONFIG_FILE = os.environ.get("CONFIG_FILE", "config.yaml")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        yaml_file=_CONFIG_FILE,
        yaml_file_encoding="utf-8",
        extra="ignore",
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        # Precedence (highest → lowest): env vars > .env > YAML > defaults.
        # Existing env/.env-driven deploys keep working unchanged; YAML is
        # an additional fallback layer for ops who prefer a single config
        # file over a long list of env vars.
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            YamlConfigSettingsSource(settings_cls),
            file_secret_settings,
        )

    DATABASE_URL: str = "postgresql+psycopg2://hapu:hapu@localhost:5432/haputele"
    JWT_SECRET: str = "dev-secret-change-me"
    JWT_ALG: str = "HS256"
    JWT_EXPIRE_MIN: int = 480

    # Session cookie controls. Auth lives in an HttpOnly cookie; CSRF defence
    # is the double-submit pattern (a non-HttpOnly companion cookie echoed
    # back as `X-CSRF-Token` on unsafe verbs). `COOKIE_SECURE=false` is for
    # local HTTP dev only — every prod deploy must keep it true.
    COOKIE_SECURE: bool = True
    COOKIE_SAMESITE: Literal["lax", "strict", "none"] = "lax"
    COOKIE_DOMAIN: str = ""  # empty → host-only cookie (recommended)

    # CORS for credentialed requests. When the frontend and API share an
    # origin (the default `/api` rewrite in next.config.mjs) this is unused;
    # set it when the browser talks to the API on a different origin. Wildcard
    # is rejected because `allow_credentials=True` forbids it.
    CORS_ALLOW_ORIGINS: str = ""  # comma-separated; empty = no cross-origin

    # First-run wizard prefill defaults. After /setup/claim succeeds,
    # runtime config (timezones, master_consent_version) is read from the
    # system_config table; these env vars are NOT consulted at request
    # time. See backend/app/services/system_config.py.
    MASTER_CONSENT_VERSION: str = "v1"
    APP_TIMEZONE: str = "Asia/Colombo"

    # LiveKit (video transport). LIVEKIT_URL is the wss:// endpoint
    # exposed to the browser; KEY/SECRET stay server-side and are used
    # only to mint short-lived JWTs.
    LIVEKIT_URL: str = ""
    LIVEKIT_API_KEY: str = ""
    LIVEKIT_API_SECRET: str = ""

    # Object storage (S3-compatible). In dev the compose `rustfs` service
    # serves at http://rustfs:9000; for real AWS S3 leave S3_ENDPOINT_URL
    # empty so boto3 hits the regional AWS endpoint. S3_FORCE_PATH_STYLE
    # must be true for rustfs/minio/most non-AWS endpoints.
    S3_ENDPOINT_URL: str = "http://rustfs:9000"
    S3_REGION: str = "us-east-1"
    S3_BUCKET: str = "haputele"
    S3_ACCESS_KEY_ID: str = ""
    S3_SECRET_ACCESS_KEY: str = ""
    S3_FORCE_PATH_STYLE: bool = True

    # Resend (transactional email). API key stays server-side. RESEND_FROM
    # must use a domain you've verified in the Resend dashboard; until a
    # domain is verified, set RESEND_FROM to "onboarding@resend.dev" and
    # note that delivery is restricted to the account-owner's email.
    # RESEND_WEBHOOK_SECRET is the Svix signing secret shown when you add
    # a webhook endpoint; required to accept POSTs on /resend/webhook.
    # When RESEND_API_KEY is empty, send_email() raises a clean 422 so
    # callers can branch on `email_not_configured` in dev/test.
    RESEND_API_KEY: str = ""
    RESEND_FROM: str = ""
    RESEND_REPLY_TO: str = ""
    RESEND_WEBHOOK_SECRET: str = ""

    # Where the frontend lives — used by the email service to build absolute
    # URLs in transactional templates (e.g. doctor invite links). No trailing
    # slash. In dev with the Next.js dev server at :3000 set
    # FRONTEND_BASE_URL=http://localhost:3000; in prod set it to your real
    # https origin. If empty, send_templated() refuses to render any template
    # that needs a link, because relative URLs in email don't resolve.
    FRONTEND_BASE_URL: str = ""

    # How long a doctor invite token is valid for, in hours. Default 72h
    # (long weekend) gives a busy clinician enough slack but is short
    # enough that a leaked link doesn't sit usable for weeks.
    DOCTOR_INVITE_TTL_HOURS: int = 72

    # Staff with no mailbox get an address at this domain (plan §3.2, D24).
    # `.local` is reserved for local-network names (RFC 6762), so nobody can
    # own it publicly and mail to it can't be delivered. The app never sends
    # mail there (services/email.py), and NewEmail accepts exactly this
    # domain although email-validator rejects every other `.local` address.
    PLACEHOLDER_EMAIL_DOMAIN: str = "haputele.local"

    # Ory admin APIs (plan §5.1). Only `api` reaches them: they're
    # unauthenticated, so they're never published (§2.7). Every account
    # write goes through services/identity.py, which calls Kratos; Hydra's
    # is used to end a revoked account's login sessions.
    KRATOS_ADMIN_URL: str = "http://kratos:4434"
    HYDRA_ADMIN_URL: str = "http://hydra:4445"
    # Kratos's public API over the internal network. Only `whoami` is called
    # on it, to find the session a browser's cookie names (§8.5).
    KRATOS_PUBLIC_URL: str = "http://kratos:4433"
    # Seconds before an admin-API call counts as Kratos being unavailable.
    IDENTITY_TIMEOUT_SECONDS: float = 5.0
    # How long a setup code (a Kratos admin recovery code, D28) stays
    # usable. 24h keeps a code mailed to a mistyped address short-lived
    # (§3.2).
    SETUP_CODE_TTL_HOURS: int = 24

    # Kratos calls the app on the internal listener (port 8001, never
    # routed by Caddy; plan §2.7, §5.2(q)): its password and recovery
    # webhooks, and its courier, which hands over recovery mail for the app
    # to deliver (§3.5). Both send this value in X-Kratos-Webhook-Secret,
    # so it must match the one in Kratos's config. Empty refuses every
    # call: fail closed.
    KRATOS_WEBHOOK_SECRET: str = ""
    # The internal listener, run next to the public API by `app.serve`.
    # Bind it only where Kratos can reach it; never publish it.
    INTERNAL_HOST: str = "0.0.0.0"
    INTERNAL_PORT: int = 8001

    # The reconcile job (scripts/identity_reconcile.py, D26): how often the
    # loop runs, how old an identity with no account must be before it's
    # deleted (a create makes the identity just before its commit), and
    # how many such deletions one run may make before it refuses, in case
    # the app and Kratos point at mismatched databases.
    IDENTITY_RECONCILE_INTERVAL_SECONDS: int = 300
    IDENTITY_RECONCILE_ORPHAN_GRACE_MINUTES: int = 60
    IDENTITY_RECONCILE_MAX_ORPHAN_DELETES: int = 25

    # How long `auth_events` keeps a row (plan §8.7, #240): a year. The
    # reconcile loop deletes older ones on each pass. 0 keeps them all.
    AUTH_EVENTS_RETENTION_DAYS: int = 365

    # Dev and CI only: deliver mail over plain SMTP (Mailpit,
    # `smtp://mailpit:1025`) when Resend isn't configured, so recovery mail
    # from Kratos's courier and the app's own mail land in Mailpit. Never
    # set in production; Resend is the only real transport.
    SMTP_URL: str = ""

    # Signing in through Hydra (plan §2.2–§2.6, §5.1). The app is the
    # confidential OIDC client `haputele-web`; ensure_oidc_client.py
    # registers it from these same values.
    #
    # The issuer is what the browser sees and what ID tokens carry in `iss`
    # (prod: https://<domain>/.ory/hydra/). The token endpoint and JWKS are
    # fetched over HYDRA_PUBLIC_INTERNAL_URL instead, because the issuer's
    # host isn't reachable from inside the container.
    OIDC_ISSUER: str = "http://localhost:4444/"
    HYDRA_PUBLIC_INTERNAL_URL: str = "http://hydra:4444"
    OIDC_CLIENT_ID: str = "haputele-web"
    OIDC_CLIENT_SECRET: str = ""
    # The callback, as the browser reaches it. Its origin is the app's
    # origin: `next` and every error redirect land there. Its directory
    # (/api/auth/) scopes the `oidc_tx_*` and `oidc_idt` cookies.
    OIDC_REDIRECT_URI: str = "http://localhost:3000/api/auth/callback"
    OIDC_POST_LOGOUT_REDIRECT_URI: str = "http://localhost:3000/login"
    # More redirect URIs for ensure_oidc_client.py to register, comma
    # separated: dev adds http://localhost:8000/auth/callback for
    # backend-only contract tests. Never a localhost URI in prod.
    OIDC_EXTRA_REDIRECT_URIS: str = ""
    # Kratos's `session.lifespan` (kratos.yml, 8h). An app session never
    # outlives the Kratos sign-in it came from: its expiry is capped at
    # auth_time plus this (D9).
    KRATOS_SESSION_LIFESPAN_MIN: int = 480


settings = Settings()

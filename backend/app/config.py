from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration. Every field can be overridden with a FOLIO_* env var."""

    model_config = SettingsConfigDict(env_prefix="FOLIO_", env_file=".env", extra="ignore")

    # Where uploaded + generated files live. Each file gets its own folder keyed by id.
    data_dir: Path = Path("data")
    # Uploads larger than this are rejected (bytes). Default 500 MB.
    max_upload_bytes: int = 500 * 1024 * 1024
    # Files older than this are swept by the cleanup task (seconds). Default 24h.
    file_ttl_seconds: int = 24 * 60 * 60
    # Allowed CORS origins for the dev frontend / desktop wrapper.
    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173", "tauri://localhost"]
    # Worker threads for background jobs.
    job_workers: int = 4
    # External binaries. Leave empty to use whatever is on PATH.
    soffice_bin: str = ""  # LibreOffice headless (Office -> PDF)
    tesseract_bin: str = ""  # Tesseract OCR
    # Default OCR languages (tesseract codes, '+'-separated).
    ocr_languages: str = "eng"
    # Built frontend to serve (SPA). None = <repo>/frontend/dist when it exists (desktop app sets this).
    static_dir: Path | None = None

    # ---- accounts & billing -------------------------------------------------------------
    # False = self-hosted open-source edition: every tool unlocked, accounts optional,
    # billing endpoints report ``enabled: false``.
    billing_enabled: bool = False
    # SQLAlchemy URL. Empty = sqlite:///<data_dir>/folio.db. A pasted Supabase ``postgresql://`` or
    # ``postgres://`` URI is rewritten to the pure-Python pg8000 driver automatically.
    database_url: str = ""
    # Postgres TLS: path to the Supabase CA certificate (Database settings > SSL configuration >
    # Download certificate). With it the server certificate is verified; without it the connection
    # is encrypted but not verified (like libpq ``sslmode=require``). Supabase's CA is not in the
    # system trust store, so ``ssl.create_default_context()`` alone cannot verify the pooler.
    database_ssl_root_cert: str = ""
    # Use the first X-Forwarded-For hop as the client IP (only behind a trusted reverse proxy).
    trust_proxy: bool = False
    # Anonymous free trial (app/trial.py) only: how many reverse proxies in front of the API append
    # to X-Forwarded-For. The client is the entry that many places from the right (1 = right-most,
    # the address the last trusted proxy saw), so a forged left-hand entry is never used.
    trusted_proxy_hops: int = 1
    # Anonymous free trial only: a header a trusted proxy sets to the client address
    # (e.g. "cf-connecting-ip" or "true-client-ip"); used before X-Forwarded-For when present.
    client_ip_header: str = ""

    # ---- anonymous free trial (hosted website, see app/trial.py) -------------------------------
    # With accounts + billing on, a visitor who is not signed in may edit and download ONE PDF
    # (as Max) per device per window instead of the Free plan's daily tasks.
    trial_enabled: bool = True
    # A device / fingerprint / network that used the trial waits this many days.
    trial_window_days: int = 14
    # How long the visitor may keep working on (and downloading) the trial document.
    trial_session_hours: float = 3
    # Soft per-network limit (offices, carriers share addresses): trials per IP per window. 0 = off.
    trial_per_ip: int = 5
    # HMAC key for the stored device / fingerprint / IP hashes. Empty = generated once and kept in
    # <data_dir>/.trial_secret (lost with the disk on hosts without a persistent volume).
    trial_secret: str = ""
    # Refuse a trial when the browser fingerprint already used one (fuzzy: identical devices match).
    trial_match_fingerprint: bool = True
    # Largest upload (MB) a visitor may try the editor on.
    trial_max_file_mb: int = 50

    # ---- Supabase Auth ----------------------------------------------------------------------
    # Accounts are enabled whenever ``supabase_url`` is set (independently of billing).
    supabase_url: str = ""
    # Publishable key (sb_publishable_...). Public; handed to the frontend by /api/auth/config.
    supabase_publishable_key: str = ""
    # Secret key (sb_secret_...). Optional: enables the Auth Admin API (MFA checks, account deletion).
    supabase_secret_key: str = ""
    supabase_jwt_audience: str = "authenticated"
    # Billing, account deletion and API-key management need aal2 when the user has a verified TOTP factor.
    require_mfa_for_sensitive: bool = True
    # Paddle Billing.
    paddle_environment: Literal["sandbox", "production"] = "sandbox"
    paddle_client_token: str = ""  # client-side token for Paddle.js
    paddle_api_key: str = ""  # server-side API key
    paddle_webhook_secret: str = ""  # notification destination secret key (pdl_ntfset_...)
    paddle_price_plus_monthly: str = ""
    paddle_price_plus_yearly: str = ""
    paddle_price_pro_monthly: str = ""
    paddle_price_pro_yearly: str = ""
    paddle_price_max_monthly: str = ""
    paddle_price_max_yearly: str = ""
    # Display only; the real trial is configured on the Paddle prices.
    trial_days: int = 7
    # Public URL of the frontend (checkout success redirect).
    public_url: str = "http://localhost:5173"

    # ---- paid plans in the desktop app (signed entitlements, see app/desktop_plan.py) ----------
    # Hosted server: Ed25519 private key that signs GET /api/auth/entitlement answers (base64 of
    # the raw 32-byte key, or PEM). Unset = that endpoint answers 503 and desktop apps stay on Free.
    entitlement_signing_key: str = ""
    # How long a signed entitlement stays valid = how long the desktop app may run offline on it.
    entitlement_ttl_days: int = 7
    # Desktop engine: base URL of the hosted API that issues entitlements. Setting it turns on
    # "desktop plans": billing/gating on, the plan of the signed-in account comes from that server,
    # local data stays single-user. Empty (self-hosted, Docker, dev) = unchanged behaviour.
    entitlement_url: str = ""
    # Desktop engine: Ed25519 public key that verifies entitlements (base64 raw 32 bytes, or PEM).
    entitlement_public_key: str = ""
    # Desktop engine: re-ask the hosted server for the plan after this many seconds.
    entitlement_refresh_seconds: int = 900
    # Desktop engine: the hosted website (pricing, checkout, account management open there).
    hosted_web_url: str = ""

    @model_validator(mode="after")
    def _desktop_plans_need_billing(self) -> Settings:
        # Desktop plans are pointless without gating: switch billing on whenever they are on.
        if self.entitlement_url.strip():
            self.billing_enabled = True
        return self

    @property
    def desktop_plans(self) -> bool:
        """This engine is a desktop app whose plan comes from a hosted server's signed entitlement."""
        return bool(self.entitlement_url.strip())

    @property
    def sign_in_enabled(self) -> bool:
        """Supabase sign-in is available (the frontend shows the sign-in UI)."""
        return bool(self.supabase_url.strip())

    @property
    def multi_tenant(self) -> bool:
        """A shared hosted server (billing on, not a single-user desktop engine)."""
        return self.billing_enabled and not self.desktop_plans

    @property
    def anonymous_trial(self) -> bool:
        """Visitors who are not signed in get the one-PDF free trial (hosted website only)."""
        return self.trial_enabled and self.multi_tenant and self.accounts_enabled

    @property
    def paddle_api_base(self) -> str:
        if self.paddle_environment == "production":
            return "https://api.paddle.com"
        return "https://sandbox-api.paddle.com"

    @property
    def accounts_enabled(self) -> bool:
        """Per-account data (library, AI spaces...) and login walls. Off on a desktop engine with
        plans: the signed-in account only decides the tier, every document stays with the one
        local owner."""
        return bool(self.supabase_url.strip()) and not self.desktop_plans

    @property
    def supabase_base(self) -> str:
        return self.supabase_url.strip().rstrip("/")

    @property
    def supabase_issuer(self) -> str:
        return f"{self.supabase_base}/auth/v1"

    def resolved_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        return f"sqlite:///{(self.data_dir / 'folio.db').resolve().as_posix()}"


settings = Settings()
settings.data_dir.mkdir(parents=True, exist_ok=True)

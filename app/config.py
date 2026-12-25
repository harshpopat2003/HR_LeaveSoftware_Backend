"""Settings, read from environment variables or a .env file."""

from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEV_SECRET = "dev-only-secret-change-me-in-production-please-0123456789"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://hr_app:hr_dev_password@localhost:5432/hr_leave"
    test_database_url: str = "postgresql+psycopg://hr_app:hr_dev_password@localhost:5432/hr_test"
    jwt_secret: str = DEV_SECRET
    jwt_algorithm: str = "HS256"
    access_token_minutes: int = 15
    refresh_token_days: int = 7
    cors_origins: str = "http://localhost:5173"
    cookie_secure: bool = False
    timezone: str = "Asia/Dubai"
    max_failed_logins: int = 5
    lockout_minutes: int = 15
    # Uploaded documents. "local" keeps files in a folder on this computer (development);
    # "r2" uses a Cloudflare R2 bucket (any S3-compatible storage works with the same settings).
    storage_backend: str = "local"
    storage_local_dir: str = ".files"
    storage_endpoint: str = ""  # https://<account id>.r2.cloudflarestorage.com
    storage_bucket: str = ""
    storage_access_key_id: str = ""
    storage_secret_access_key: str = ""
    storage_region: str = "auto"
    # email (S, 2026-12-18): Resend. Without a key, emails are written to backend/.mail/ instead (development).
    resend_api_key: str = ""
    email_from: str = "HRMS Sabin <hrms@example.com>"
    email_reply_to: str = ""
    # leave approval emails, the weekly HR email and the passport reminder are sent by the app itself
    # (app/mail_worker.py); false stops them
    send_automatic_emails: bool = True
    # the address people open the app at, used in emails, e.g. https://hrms.sabinplastic.com
    app_url: str = "http://localhost:5173"

    @field_validator("database_url", "test_database_url")
    @classmethod
    def use_psycopg_driver(cls, v: str) -> str:
        """Hosts such as Railway give 'postgresql://' or 'postgres://'; SQLAlchemy needs the psycopg driver named."""
        for prefix in ("postgresql://", "postgres://"):
            if v.startswith(prefix):
                return "postgresql+psycopg://" + v[len(prefix) :]
        return v

    def check_production(self) -> None:
        """With HTTPS cookies on (production), refuse to start with the development secret."""
        if self.cookie_secure and (self.jwt_secret == DEV_SECRET or len(self.jwt_secret) < 32):
            raise RuntimeError("Set JWT_SECRET to a long random value (32+ characters) before running in production.")
        if self.storage_backend == "r2" and not all(
            (self.storage_endpoint, self.storage_bucket, self.storage_access_key_id, self.storage_secret_access_key)
        ):
            raise RuntimeError(
                "STORAGE_BACKEND=r2 needs STORAGE_ENDPOINT, STORAGE_BUCKET, STORAGE_ACCESS_KEY_ID and "
                "STORAGE_SECRET_ACCESS_KEY."
            )

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()

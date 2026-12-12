"""Settings: env-driven with dev defaults so no-DB export never needs secrets."""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings, overridable via environment / .env file."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://nagame:change-me@db:5432/nagame"
    library_path: str = "/var/lib/nagame/library"
    inbox_path: str = "/var/lib/nagame/inbox"
    # True only behind a host-locked origin: session cookie gets the __Host- prefix.
    cookie_host_locked: bool = False
    # Ingress caps (#10): spec defaults, overridable for tests/ops.
    upload_max_bytes: int = 1024**3
    url_max_bytes: int = 200 * 1024**2
    zip_max_uncompressed_bytes: int = 1024**3
    zip_max_entries: int = 10_000
    zip_max_ratio: float = 100.0

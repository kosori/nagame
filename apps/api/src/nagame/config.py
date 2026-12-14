"""Settings: env-driven with dev defaults so no-DB export/tests never need
secrets. Compose (infra/compose.yaml) is the guarded boundary: it refuses
to interpolate POSTGRES_PASSWORD absent/empty, so the default below is
never a production credential path."""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings, overridable via environment / .env file."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    log_level: str = "INFO"
    database_url: str = "postgresql+psycopg://nagame:change-me@db:5432/nagame"
    library_path: str = "/var/lib/nagame/library"
    inbox_path: str = "/var/lib/nagame/inbox"
    # P1: worker-service inbox drain (env INBOX_WATCH=true enables the loop).
    inbox_watch: bool = False
    inbox_poll_seconds: float = 5.0
    # True only behind a host-locked origin: session cookie gets the __Host- prefix.
    cookie_host_locked: bool = False
    job_poll_seconds: float = 1.0
    job_lease_seconds: float = 300.0
    job_backoff_base_seconds: float = 1.0
    job_max_attempts: int = 3
    # Preview child caps (defaults mirror nagame.preview.PreviewCaps).
    preview_timeout_seconds: float = 60.0
    preview_memory_bytes: int = 1024 * 1024 * 1024
    # worker-ai load gate: pause AI claiming above this load average
    # (None = one runnable per CPU core); disabled entirely when False.
    ai_gate_enabled: bool = True
    ai_max_load_average: float | None = None
    # Ingress caps (#10): spec defaults, overridable for tests/ops.
    upload_max_bytes: int = 1024**3
    url_max_bytes: int = 200 * 1024**2
    zip_max_uncompressed_bytes: int = 1024**3
    zip_max_entries: int = 10_000
    zip_max_ratio: float = 100.0

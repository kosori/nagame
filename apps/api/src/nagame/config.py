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

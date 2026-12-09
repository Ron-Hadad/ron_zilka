"""Runtime configuration, read from environment variables and an optional `.env` file."""

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="RON_ZILKA_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    data_dir: Path = Path("data")
    database_url: str | None = Field(
        default=None,
        description="SQLAlchemy URL. Defaults to a SQLite file inside `data_dir`.",
    )

    http_timeout_seconds: float = 30.0
    http_concurrency: int = 8
    user_agent: str = (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )

    min_delay_seconds: float = 3.0
    max_delay_seconds: float = 8.0

    headless: bool = True
    browser_profile_dir: Path | None = Field(
        default=None,
        description="Persistent Playwright profile. Defaults to `data_dir/browser-profile`.",
    )
    captcha_wait_seconds: float = 180.0

    @property
    def resolved_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        return f"sqlite:///{(self.data_dir / 'ron_zilka.sqlite3').resolve()}"

    @property
    def resolved_browser_profile_dir(self) -> Path:
        return self.browser_profile_dir or self.data_dir / "browser-profile"

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()

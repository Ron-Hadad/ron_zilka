"""Runtime configuration, read from environment variables and an optional `.env` file."""

from functools import lru_cache
from pathlib import Path
from typing import Self

from pydantic import Field, model_validator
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

    rights_timeout_seconds: float = 60.0
    rights_concurrency: int = 2
    rights_min_delay_seconds: float = 1.0
    rights_max_delay_seconds: float = 3.0
    rights_max_age_days: int = 90

    headless: bool = True
    browser_profile_dir: Path | None = Field(
        default=None,
        description="Persistent Playwright profile. Defaults to `data_dir/browser-profile`.",
    )
    browser_executable_path: Path | None = Field(
        default=None,
        description="Optional path to a local Chromium/Chrome executable.",
    )
    browser_channel: str | None = Field(
        default=None,
        description="Optional Playwright browser channel (for example: 'chrome', 'msedge').",
    )
    auto_install_browser: bool = Field(
        default=False,
        description="Download Playwright Chromium automatically if the browser binary is missing.",
    )
    captcha_wait_seconds: float = 180.0

    @model_validator(mode="after")
    def _validate_browser_target(self) -> Self:
        if self.browser_executable_path is not None and self.browser_channel is not None:
            raise ValueError("Set either browser_executable_path or browser_channel, not both.")
        return self

    @property
    def resolved_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        return f"sqlite:///{(self.data_dir / 'ron_zilka.sqlite3').resolve()}"

    @property
    def resolved_browser_profile_dir(self) -> Path:
        return self.browser_profile_dir or self.data_dir / "browser-profile"

    @property
    def rights_dir(self) -> Path:
        return self.data_dir / "rights"

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()

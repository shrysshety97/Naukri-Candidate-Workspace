"""Application settings loaded from environment variables and `.env`."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _default_project_root() -> Path:
    return Path(__file__).resolve().parents[2]


class AppSettings(BaseSettings):
    """Typed runtime settings for naukri-candidate-workspace."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    project_root: Path = Field(default_factory=_default_project_root, alias="PROJECT_ROOT")
    auto_login_on_select: bool = Field(default=True, alias="AUTO_LOGIN_ON_SELECT")
    database_url: str = Field(default="sqlite:///data/app.db", alias="DATABASE_URL")
    candidates_config_path: Path = Field(
        default=Path("config/candidates.json"),
        alias="CANDIDATES_CONFIG_PATH",
    )
    follow_up_days: int = Field(default=7, ge=1, le=365, alias="FOLLOW_UP_DAYS")
    naukri_base_url: str = Field(
        default="https://www.naukri.com",
        alias="NAUKRI_BASE_URL",
    )
    scrape_delay_min_sec: float = Field(default=3.0, ge=0.0, alias="SCRAPE_DELAY_MIN_SEC")
    scrape_delay_max_sec: float = Field(default=8.0, ge=0.0, alias="SCRAPE_DELAY_MAX_SEC")
    max_jobs_per_search: int = Field(default=50, ge=1, le=50, alias="MAX_JOBS_PER_SEARCH")
    block_backoff_cycles: int = Field(default=3, ge=1, le=20, alias="BLOCK_BACKOFF_CYCLES")
    playwright_headless: bool = Field(default=False, alias="PLAYWRIGHT_HEADLESS")

    @model_validator(mode="after")
    def _validate_delay_bounds(self) -> AppSettings:
        if self.scrape_delay_max_sec < self.scrape_delay_min_sec:
            raise ValueError(
                "SCRAPE_DELAY_MAX_SEC must be greater than or equal to SCRAPE_DELAY_MIN_SEC."
            )
        return self

    def resolve_path(self, path: Path | str) -> Path:
        """Resolve a relative path against ``project_root``."""
        candidate = Path(path)
        if candidate.is_absolute():
            return candidate
        return (self.project_root / candidate).resolve()

    def resolved_candidates_config_path(self) -> Path:
        """Return the absolute path to candidates.json."""
        return self.resolve_path(self.candidates_config_path)

    def resolved_database_url(self) -> str:
        """Return DATABASE_URL with relative SQLite paths anchored to project_root."""
        if self.database_url.startswith("sqlite:///"):
            raw_path = self.database_url.removeprefix("sqlite:///")
            if raw_path == ":memory:":
                return self.database_url
            db_path = self.resolve_path(raw_path)
            db_path.parent.mkdir(parents=True, exist_ok=True)
            return f"sqlite:///{db_path.as_posix()}"
        return self.database_url


@lru_cache(maxsize=1)
def get_settings() -> AppSettings:
    """Return cached application settings."""
    return AppSettings()

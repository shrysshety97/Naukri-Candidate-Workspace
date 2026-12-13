"""Pydantic v2 schemas for candidate configuration and in-memory credentials."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

_SAFE_ID_PATTERN = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
_ENV_VAR_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class NaukriAuthConfig(BaseModel):
    """Credential reference block for a candidate's Naukri account."""

    model_config = ConfigDict(extra="forbid")

    username: str
    password: SecretStr | None = None
    password_env: str | None = None

    @field_validator("username")
    @classmethod
    def _validate_username(cls, value: str) -> str:
        clean = value.strip()
        if not clean:
            raise ValueError("naukri.username must not be empty.")
        return clean

    @field_validator("password_env")
    @classmethod
    def _validate_password_env(cls, value: str | None) -> str | None:
        if value is None:
            return None
        clean = value.strip()
        if not clean:
            return None
        if not _ENV_VAR_PATTERN.match(clean):
            raise ValueError(
                f"naukri.password_env '{clean}' must be a valid environment variable name."
            )
        return clean

    @model_validator(mode="after")
    def _ensure_credential_source_present(self) -> NaukriAuthConfig:
        has_env = bool(self.password_env)
        has_plain = self.password is not None and bool(self.password.get_secret_value())
        if not has_env and not has_plain:
            raise ValueError(
                "naukri credentials must specify at least 'password_env' or 'password'."
            )
        return self


class CandidatePreferences(BaseModel):
    """Job search preferences and score thresholds for a candidate."""

    model_config = ConfigDict(extra="forbid")

    target_roles: list[str]
    locations: list[str] = Field(default_factory=list)
    max_experience_years: float = Field(ge=0, le=50)
    min_match_score: float = Field(default=40.0, ge=0.0, lt=100.0)

    @field_validator("target_roles")
    @classmethod
    def _validate_target_roles(cls, roles: list[str]) -> list[str]:
        cleaned = [r.strip() for r in roles if r and r.strip()]
        if not cleaned:
            raise ValueError("preferences.target_roles must contain at least one role.")
        return cleaned

    @field_validator("locations")
    @classmethod
    def _validate_locations(cls, locs: list[str]) -> list[str]:
        return [loc.strip() for loc in locs if loc and loc.strip()]


class CandidateConfig(BaseModel):
    """Configuration entry for one candidate."""

    model_config = ConfigDict(extra="forbid")

    id: str
    display_name: str
    enabled: bool = True
    resume_dir: Path
    naukri: NaukriAuthConfig
    preferences: CandidatePreferences

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        clean = value.strip()
        if not _SAFE_ID_PATTERN.match(clean):
            raise ValueError(
                "Candidate id must start with an alphanumeric character and contain only "
                "letters, digits, underscores, or hyphens (1-64 chars)."
            )
        return clean

    @field_validator("display_name")
    @classmethod
    def _validate_display_name(cls, value: str) -> str:
        clean = value.strip()
        if not clean:
            raise ValueError("display_name must not be empty.")
        return clean

    @field_validator("resume_dir")
    @classmethod
    def _validate_resume_dir(cls, value: Path) -> Path:
        raw = str(value).strip()
        if not raw or raw in {".", "./"}:
            raise ValueError("resume_dir must point to a candidate directory.")
        if ".." in Path(raw).parts:
            raise ValueError("resume_dir must not contain '..' path traversal segments.")
        return Path(raw)


class CandidatesFileConfig(BaseModel):
    """Top-level schema for config/candidates.json."""

    model_config = ConfigDict(extra="forbid")

    candidates: list[CandidateConfig]

    @model_validator(mode="after")
    def _validate_unique_ids(self) -> CandidatesFileConfig:
        seen: set[str] = set()
        duplicates: list[str] = []
        for candidate in self.candidates:
            if candidate.id in seen:
                duplicates.append(candidate.id)
            seen.add(candidate.id)
        if duplicates:
            dup_list = ", ".join(sorted(set(duplicates)))
            raise ValueError(f"Duplicate candidate ids found in config: {dup_list}")
        return self


class ResolvedCredentials(BaseModel):
    """In-memory resolved credentials for a single candidate."""

    model_config = ConfigDict(frozen=True)

    candidate_id: str
    username: str
    masked_username: str
    password: SecretStr
    source: Literal["env", "json"]
    used_plaintext_fallback: bool

    def __repr__(self) -> str:
        return (
            f"ResolvedCredentials(candidate_id={self.candidate_id!r}, "
            f"masked_username={self.masked_username!r}, "
            f"source={self.source!r}, "
            f"used_plaintext_fallback={self.used_plaintext_fallback!r})"
        )

    def __str__(self) -> str:
        return self.__repr__()


class CandidatePaths(BaseModel):
    """Resolved workspace directories for a single candidate."""

    model_config = ConfigDict(frozen=True)

    candidate_id: str
    candidate_root: Path
    resume_dir: Path
    browser_profile_dir: Path
    exports_dir: Path
    screenshots_dir: Path

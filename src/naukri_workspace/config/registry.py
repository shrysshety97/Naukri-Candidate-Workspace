"""Candidate registry loading, sorting, directory isolation, and credential resolution."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path

from pydantic import ValidationError

from naukri_workspace.config.models import (
    CandidateConfig,
    CandidatePaths,
    CandidatesFileConfig,
    ResolvedCredentials,
)
from naukri_workspace.logging_utils import mask_username, register_secret


class ConfigValidationError(ValueError):
    """Raised when candidates.json is missing, unreadable, or fails schema validation."""


class CredentialResolutionError(RuntimeError):
    """Raised when neither password_env nor fallback password yields credentials."""


def _format_validation_error(exc: ValidationError) -> str:
    lines: list[str] = []
    for err in exc.errors():
        loc = ".".join(str(part) for part in err.get("loc", ())) or "<root>"
        msg = err.get("msg", "Invalid value")
        lines.append(f"  - {loc}: {msg}")
    return "\n".join(lines)


def load_candidates_config(config_path: Path | str) -> CandidatesFileConfig:
    """Load and validate ``candidates.json`` using Pydantic v2 with clear errors."""
    path = Path(config_path)
    if not path.exists():
        raise ConfigValidationError(
            f"Candidate configuration file not found at '{path}'. "
            "Copy 'config/candidates.example.json' to 'config/candidates.json' and fill in entries."
        )
    if not path.is_file():
        raise ConfigValidationError(f"Candidate configuration path '{path}' is not a file.")

    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigValidationError(
            f"Failed to read candidate configuration '{path}': {exc}"
        ) from exc

    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ConfigValidationError(
            f"Malformed JSON in '{path}' at line {exc.lineno}, column {exc.colno}: {exc.msg}"
        ) from exc

    if not isinstance(payload, dict):
        raise ConfigValidationError(
            f"Invalid candidate configuration in '{path}': root JSON value must be an object."
        )

    try:
        config = CandidatesFileConfig.model_validate(payload)
    except ValidationError as exc:
        formatted = _format_validation_error(exc)
        raise ConfigValidationError(
            f"Invalid candidate configuration in '{path}':\n{formatted}"
        ) from exc

    for candidate in config.candidates:
        if candidate.naukri.password is not None:
            register_secret(candidate.naukri.password.get_secret_value())

    return config


def list_enabled_candidates(config: CandidatesFileConfig) -> list[CandidateConfig]:
    """Return enabled candidates sorted alphabetically by display_name."""
    enabled = [candidate for candidate in config.candidates if candidate.enabled]
    return sorted(enabled, key=lambda c: (c.display_name.casefold(), c.id))


def get_candidate_by_id(config: CandidatesFileConfig, candidate_id: str) -> CandidateConfig:
    """Lookup a candidate by exact id or raise ConfigValidationError."""
    for candidate in config.candidates:
        if candidate.id == candidate_id:
            return candidate
    raise ConfigValidationError(f"Unknown candidate id '{candidate_id}'.")


def resolve_credentials(
    candidate: CandidateConfig,
    environ: Mapping[str, str] | None = None,
) -> ResolvedCredentials:
    """Resolve candidate credentials in memory: env variable first, JSON password second."""
    env = os.environ if environ is None else environ
    auth = candidate.naukri
    masked = mask_username(auth.username)

    if auth.password_env:
        env_secret = env.get(auth.password_env)
        if env_secret is not None and env_secret != "":
            register_secret(env_secret)
            return ResolvedCredentials(
                candidate_id=candidate.id,
                username=auth.username,
                masked_username=masked,
                password=env_secret,
                source="env",
                used_plaintext_fallback=False,
            )

    if auth.password is not None:
        json_secret = auth.password.get_secret_value()
        if json_secret != "":
            register_secret(json_secret)
            return ResolvedCredentials(
                candidate_id=candidate.id,
                username=auth.username,
                masked_username=masked,
                password=json_secret,
                source="json",
                used_plaintext_fallback=True,
            )

    env_hint = (
        f"environment variable '{auth.password_env}'"
        if auth.password_env
        else "any environment variable"
    )
    raise CredentialResolutionError(
        f"Could not resolve Naukri password for candidate '{candidate.id}' ({masked}): "
        f"{env_hint} is not set and no fallback JSON password is provided."
    )


def ensure_candidate_dirs(
    candidate: CandidateConfig,
    project_root: Path | str,
) -> CandidatePaths:
    """Resolve and create isolated directories for one candidate."""
    root = Path(project_root).resolve()
    raw_resume_dir = candidate.resume_dir
    resume_dir = (
        raw_resume_dir if raw_resume_dir.is_absolute() else (root / raw_resume_dir)
    ).resolve()

    candidate_root = (root / "data" / "candidates" / candidate.id).resolve()
    browser_profile_dir = candidate_root / "browser_profile"
    exports_dir = candidate_root / "exports"
    screenshots_dir = candidate_root / "screenshots"

    for directory in (
        candidate_root,
        resume_dir,
        browser_profile_dir,
        exports_dir,
        screenshots_dir,
    ):
        directory.mkdir(parents=True, exist_ok=True)

    return CandidatePaths(
        candidate_id=candidate.id,
        candidate_root=candidate_root,
        resume_dir=resume_dir,
        browser_profile_dir=browser_profile_dir,
        exports_dir=exports_dir,
        screenshots_dir=screenshots_dir,
    )

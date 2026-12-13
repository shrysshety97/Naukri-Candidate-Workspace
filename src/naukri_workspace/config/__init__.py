"""Candidate configuration models and registry loader."""

from naukri_workspace.config.models import (
    CandidateConfig,
    CandidatePaths,
    CandidatePreferences,
    CandidatesFileConfig,
    NaukriAuthConfig,
    ResolvedCredentials,
)
from naukri_workspace.config.registry import (
    ConfigValidationError,
    CredentialResolutionError,
    ensure_candidate_dirs,
    get_candidate_by_id,
    list_enabled_candidates,
    load_candidates_config,
    resolve_credentials,
)

__all__ = [
    "CandidateConfig",
    "CandidatePaths",
    "CandidatePreferences",
    "CandidatesFileConfig",
    "ConfigValidationError",
    "CredentialResolutionError",
    "NaukriAuthConfig",
    "ResolvedCredentials",
    "ensure_candidate_dirs",
    "get_candidate_by_id",
    "list_enabled_candidates",
    "load_candidates_config",
    "resolve_credentials",
]

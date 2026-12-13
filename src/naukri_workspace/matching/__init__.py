"""Job matching engine: hard experience filtering and rescaled multi-factor scoring."""

from naukri_workspace.matching.experience import (
    ExperienceRange,
    parse_experience_range,
    passes_experience_filter,
)
from naukri_workspace.matching.scorer import (
    JobMatchInput,
    MatchResult,
    format_score_breakdown,
    is_legacy_breakdown,
    score_job_against_candidate,
)

__all__ = [
    "ExperienceRange",
    "JobMatchInput",
    "MatchResult",
    "format_score_breakdown",
    "is_legacy_breakdown",
    "parse_experience_range",
    "passes_experience_filter",
    "score_job_against_candidate",
]

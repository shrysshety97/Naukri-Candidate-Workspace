"""Job matching scorer using only Job Designation (Role) and Experience."""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any

from pydantic import BaseModel, Field

from naukri_workspace.config.models import CandidateConfig
from naukri_workspace.matching.experience import (
    ExperienceRange,
    parse_experience_range,
    passes_experience_filter,
)
from naukri_workspace.resume.models import ParsedResume

_TITLE_TOKEN_ALIASES: dict[str, str] = {
    "sr": "senior",
    "jr": "junior",
    "dev": "developer",
    "devs": "developer",
    "eng": "engineer",
    "engg": "engineer",
    "fullstack": "full stack",
    "devops": "devops",
    "sre": "site reliability engineer",
    "qa": "quality assurance",
    "bi": "business intelligence",
    "ml": "machine learning",
    "ai": "artificial intelligence",
}

_GENERIC_TITLE_TOKENS: frozenset[str] = frozenset(
    {
        "senior",
        "junior",
        "lead",
        "staff",
        "principal",
        "associate",
        "intern",
        "trainee",
        "engineer",
        "developer",
        "architect",
        "specialist",
        "analyst",
        "manager",
        "administrator",
        "consultant",
        "executive",
        "coordinator",
    }
)

_LEGACY_BREAKDOWN_KEYS: frozenset[str] = frozenset(
    {
        "skills_overlap",
        "title_similarity",
        "semantic_tfidf",
        "location",
        "raw_tfidf_cosine",
    }
)


class JobMatchInput(BaseModel):
    """Normalized job fields supplied to the matching scorer."""

    title: str
    company: str
    location: str = ""
    experience_text: str = ""
    skills: list[str] = Field(default_factory=list)
    description_snippet: str = ""


class MatchResult(BaseModel):
    """Score output and component breakdown for one candidate-job pair."""

    total_score: float
    passed_experience_filter: bool
    passed_threshold: bool
    experience_range: ExperienceRange
    breakdown: dict[str, float]


def _normalize_title_tokens(text: str) -> set[str]:
    raw_tokens = re.findall(r"[a-z0-9\+#]+", text.casefold())
    expanded: set[str] = set()
    for tok in raw_tokens:
        if len(tok) <= 1 and tok not in {"c"}:
            continue
        mapped = _TITLE_TOKEN_ALIASES.get(tok, tok)
        for sub in mapped.split():
            expanded.add(sub)
    return expanded


def _score_designation(
    job_title: str,
    target_roles: list[str],
    resume_titles: list[str],
) -> float:
    """Score job designation similarity out of 70 points."""
    job_clean = re.sub(r"\s+", " ", job_title.strip().casefold())
    if not job_clean:
        return 0.0
    job_tokens = _normalize_title_tokens(job_clean)

    candidates = [*target_roles, *resume_titles]
    if not candidates:
        return 0.0

    best_ratio = 0.0
    for role in candidates:
        role_clean = re.sub(r"\s+", " ", role.strip().casefold())
        if not role_clean:
            continue
        if role_clean == job_clean:
            return 70.0
        role_tokens = _normalize_title_tokens(role_clean)
        if role_tokens and role_tokens == job_tokens:
            return 70.0

        seq_ratio = SequenceMatcher(None, role_clean, job_clean).ratio()
        shared = role_tokens & job_tokens
        if not shared:
            # No shared designation tokens: dampen character-level similarity so
            # unrelated titles cannot cross the 40% threshold on experience alone.
            best_ratio = max(best_ratio, min(0.12, 0.20 * seq_ratio))
            continue

        domain_shared = shared - _GENERIC_TITLE_TOKENS
        if not domain_shared:
            # Sharing only generic words like "senior" or "engineer" without a
            # matching role domain (e.g. "Senior Data Scientist" vs "Senior DevOps Engineer")
            # must stay <= 40% total even with full experience points.
            best_ratio = max(best_ratio, min(0.14, 0.25 * seq_ratio))
            continue

        recall = len(shared) / len(role_tokens) if role_tokens else 0.0
        jaccard = len(shared) / len(role_tokens | job_tokens)
        containment = 0.90 if (role_clean in job_clean or job_clean in role_clean) else 0.0
        token_blend = 0.60 * recall + 0.25 * jaccard + 0.15 * seq_ratio
        best_ratio = max(best_ratio, containment, token_blend)

    return round(min(70.0, 70.0 * best_ratio), 2)


def _score_experience(
    exp_range: ExperienceRange,
    resume_exp_years: float,
    candidate_max_exp: float,
) -> float:
    """Score experience fit out of 30 points."""
    if exp_range.min_years is None and exp_range.max_years is None:
        return 20.0

    min_req = exp_range.min_years if exp_range.min_years is not None else 0.0
    max_req = exp_range.max_years

    effective_exp = max(resume_exp_years, 0.0)
    if effective_exp < min_req:
        # Within candidate's max_experience_years budget (hard filter passed)
        gap = min_req - effective_exp
        return round(max(15.0, 30.0 - 6.0 * gap), 2)

    if max_req is None or effective_exp <= max_req:
        return 30.0

    excess = effective_exp - max_req
    if effective_exp <= candidate_max_exp + 1.0:
        return round(max(18.0, 30.0 - 4.0 * excess), 2)
    return round(max(12.0, 30.0 - 5.0 * excess), 2)


def score_job_against_candidate(
    job: JobMatchInput,
    resume: ParsedResume,
    candidate: CandidateConfig,
) -> MatchResult:
    """Compute 0-100 match score from Job Designation (70) and Experience (30) only."""
    exp_range = parse_experience_range(job.experience_text)
    passed_exp = passes_experience_filter(
        exp_range,
        candidate.preferences.max_experience_years,
    )

    designation_pts = _score_designation(
        job.title,
        candidate.preferences.target_roles,
        resume.titles,
    )
    exp_pts = (
        _score_experience(
            exp_range,
            resume.experience_years,
            candidate.preferences.max_experience_years,
        )
        if passed_exp
        else 0.0
    )

    total = round(min(100.0, designation_pts + exp_pts), 2)
    threshold = candidate.preferences.min_match_score
    passed_threshold = passed_exp and (total > threshold)

    breakdown = {
        "designation_match": designation_pts,
        "experience_fit": exp_pts,
        "total_score": total,
    }
    return MatchResult(
        total_score=total,
        passed_experience_filter=passed_exp,
        passed_threshold=passed_threshold,
        experience_range=exp_range,
        breakdown=breakdown,
    )


def is_legacy_breakdown(breakdown: dict[str, Any] | None) -> bool:
    """Return True when a stored job breakdown predates Designation (70) + Experience (30)."""
    if not breakdown:
        return True
    if "designation_match" not in breakdown or "experience_fit" not in breakdown:
        return True
    return any(key in breakdown for key in _LEGACY_BREAKDOWN_KEYS)


def format_score_breakdown(breakdown: dict[str, float]) -> str:
    """Render concise tooltip/caption string for a job's score breakdown."""
    return (
        f"Designation {breakdown.get('designation_match', 0):.1f}/70 | "
        f"Experience {breakdown.get('experience_fit', 0):.1f}/30"
    )

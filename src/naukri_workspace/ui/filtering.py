"""Pure filtering and DataFrame shaping helpers shared across all tabs and exports."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Literal

import pandas as pd
from pydantic import BaseModel, Field

from naukri_workspace.db.models import Job
from naukri_workspace.matching import format_score_breakdown

APPLY_TYPE_LABELS: dict[str, str] = {
    "direct": "Direct Apply",
    "bot": "Apply via Bot",
    "external": "External Site",
    "unknown": "Unknown",
}

POSTED_WITHIN_DELTAS: dict[str, timedelta] = {
    "24h": timedelta(hours=24),
    "3d": timedelta(days=3),
    "7d": timedelta(days=7),
    "30d": timedelta(days=30),
}

_LOC_PREFIX_RE = re.compile(r"(?i)^(?:hybrid|temp\.?\s*wfh|work\s+from\s+home)\s*[-–—:]\s*")
_LOC_ALIASES: dict[str, str] = {
    "bangalore": "Bengaluru",
    "bengaluru": "Bengaluru",
    "gurgaon": "Gurugram",
    "gurugram": "Gurugram",
    "remote": "Remote",
    "wfh": "Remote",
    "work from home": "Remote",
}

_WORD_ALIASES: dict[str, tuple[str, ...]] = {
    "sr": ("sr", "senior"),
    "senior": ("senior", "sr"),
    "jr": ("jr", "junior"),
    "junior": ("junior", "jr"),
    "dev": ("dev", "developer"),
    "developer": ("developer", "dev"),
    "eng": ("eng", "engineer"),
    "engineer": ("engineer", "eng"),
    "sre": ("sre", "site reliability"),
    "mlops": ("mlops", "devops"),
}


class JobFilterCriteria(BaseModel):
    """Unified filter specification applied identically across UI tabs and exports."""

    search_text: str = ""
    role_keyword: str = ""
    apply_types: list[str] = Field(
        default_factory=lambda: ["direct", "bot", "external", "unknown"]
    )
    score_min: float = 40.0
    score_max: float = 100.0
    posted_within: Literal["All", "24h", "3d", "7d", "30d"] = "All"
    locations: list[str] = Field(default_factory=list)
    companies: list[str] = Field(default_factory=list)


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _collapse_separators(text: str) -> str:
    return re.sub(r"[\s\-_./]+", "", text.casefold())


def _token_variants(token: str) -> tuple[str, ...]:
    t = token.casefold()
    return _WORD_ALIASES.get(t, (t,))


def _single_clause_matches(clause: str, target: str) -> bool:
    c_clean = clause.strip().casefold()
    if not c_clean:
        return True
    t_clean = target.casefold()
    if c_clean in t_clean:
        return True
    c_collapsed = _collapse_separators(c_clean)
    t_collapsed = _collapse_separators(t_clean)
    if c_collapsed and c_collapsed in t_collapsed:
        return True

    # Multi-word matching: every meaningful word (or its title alias) must appear in target
    words = [w for w in re.split(r"[\s,/|]+", c_clean) if w and w not in {"-", "&"}]
    if not words:
        return True
    target_words = set(re.findall(r"[a-z0-9\+#.]+", t_clean))
    for word in words:
        variants = _token_variants(word)
        if not any(
            v in target_words or v in t_clean or _collapse_separators(v) in t_collapsed
            for v in variants
        ):
            return False
    return True


def _flexible_match(query: str, target: str) -> bool:
    q_clean = query.strip()
    if not q_clean:
        return True
    # Comma or pipe separates OR alternatives; spaces within a clause require all words
    clauses = [part.strip() for part in re.split(r"[,|]+", q_clean) if part.strip()]
    if not clauses:
        return True
    return any(_single_clause_matches(clause, target) for clause in clauses)


def _split_location_tokens(raw_location: str) -> list[str]:
    cleaned = _LOC_PREFIX_RE.sub("", (raw_location or "").strip())
    if not cleaned:
        return []
    tokens: list[str] = []
    seen: set[str] = set()
    for part in re.split(r"[,/|]+", cleaned):
        part_clean = re.sub(r"\([^)]*\)", "", part).strip(" -:\t")
        if not part_clean:
            continue
        canonical = _LOC_ALIASES.get(part_clean.casefold(), part_clean)
        key = canonical.casefold()
        if key not in seen:
            seen.add(key)
            tokens.append(canonical)
    return tokens


def extract_location_options(jobs: Sequence[Job]) -> list[str]:
    """Extract clean deduplicated city/location options from compound Naukri locations."""
    by_key: dict[str, str] = {}
    for job in jobs:
        for token in _split_location_tokens(job.location):
            key = token.casefold()
            if key not in by_key:
                by_key[key] = token
    return sorted(by_key.values(), key=str.casefold)


def _location_matches(job_location: str, allowed_locations: list[str]) -> bool:
    if not allowed_locations:
        return True
    job_tokens = {tok.casefold() for tok in _split_location_tokens(job_location)}
    job_raw_cf = (job_location or "").casefold()
    for loc in allowed_locations:
        loc_norm = _LOC_ALIASES.get(loc.strip().casefold(), loc.strip()).casefold()
        if loc_norm in job_tokens or (loc_norm and loc_norm in job_raw_cf):
            return True
    return False


def format_posted_time_display(job: Job) -> str:
    """Format posted time clearly, flagging computed approximate timestamps."""
    approx_dt = _as_utc(job.posted_time_approx)
    raw = (job.posted_time_raw or "").strip()
    if job.is_posted_time_approx:
        if approx_dt is not None and raw:
            return f"~{approx_dt.strftime('%Y-%m-%d %H:%M')} ({raw})"
        if approx_dt is not None:
            return f"~{approx_dt.strftime('%Y-%m-%d %H:%M')} (approx)"
        return f"{raw} (approx)" if raw else "approx"
    if raw:
        return raw
    if approx_dt is not None:
        return approx_dt.strftime("%Y-%m-%d %H:%M")
    return ""


def _passes_posted_within(
    job: Job,
    delta: timedelta | None,
    now: datetime,
) -> bool:
    if delta is None:
        return True
    posted_dt = _as_utc(job.posted_time_approx) or _as_utc(job.scraped_at)
    if posted_dt is None:
        return False
    # Give approximate relative timestamps (e.g. "1 day ago") a 1-hour grace window
    # so they are not dropped seconds after scraping.
    grace = timedelta(hours=1) if job.is_posted_time_approx else timedelta(0)
    return posted_dt >= (now - delta - grace)


def filter_jobs(
    jobs: Sequence[Job],
    criteria: JobFilterCriteria,
    *,
    min_threshold_exclusive: float = 40.0,
    reference_time: datetime | None = None,
) -> list[Job]:
    """Filter a candidate's jobs consistently across UI tabs and Excel/CSV exports."""
    now = _as_utc(reference_time) or datetime.now(UTC)
    search_q = criteria.search_text.strip()
    role_q = criteria.role_keyword.strip()
    allowed_types = {t.casefold() for t in criteria.apply_types} if criteria.apply_types else set()
    allowed_comps = {c.casefold() for c in criteria.companies} if criteria.companies else set()
    delta = POSTED_WITHIN_DELTAS.get(criteria.posted_within)

    matched: list[Job] = []
    for job in jobs:
        if job.match_score <= min_threshold_exclusive:
            continue
        if criteria.score_min > min_threshold_exclusive and job.match_score < criteria.score_min:
            continue
        if job.match_score > criteria.score_max:
            continue

        if criteria.apply_types == []:
            continue
        if allowed_types and job.apply_type.casefold() not in allowed_types:
            continue

        if search_q:
            haystack = " ".join(
                [
                    job.title,
                    job.company,
                    " ".join(job.skills_json or []),
                ]
            )
            if not _flexible_match(search_q, haystack):
                continue

        if role_q and not _flexible_match(role_q, job.title):
            continue

        if not _location_matches(job.location, criteria.locations):
            continue

        if allowed_comps and job.company.casefold() not in allowed_comps:
            continue

        if not _passes_posted_within(job, delta, now):
            continue

        matched.append(job)

    matched.sort(key=lambda j: (-j.match_score, j.id))
    return matched


def summarize_filter_drop_reasons(
    jobs: Sequence[Job],
    criteria: JobFilterCriteria,
    *,
    min_threshold_exclusive: float = 40.0,
    reference_time: datetime | None = None,
) -> list[str]:
    """Explain which active filters excluded all jobs when matched jobs exist."""
    if not jobs:
        return []
    now = _as_utc(reference_time) or datetime.now(UTC)
    reasons: list[str] = []

    if criteria.search_text.strip():
        cnt = sum(
            1
            for j in jobs
            if _flexible_match(
                criteria.search_text,
                f"{j.title} {j.company} {' '.join(j.skills_json or [])}",
            )
        )
        reasons.append(f"Search `{criteria.search_text.strip()}` matches {cnt}/{len(jobs)}")
    if criteria.role_keyword.strip():
        cnt = sum(1 for j in jobs if _flexible_match(criteria.role_keyword, j.title))
        reasons.append(f"Role keyword `{criteria.role_keyword.strip()}` matches {cnt}/{len(jobs)}")
    if criteria.posted_within != "All":
        delta = POSTED_WITHIN_DELTAS[criteria.posted_within]
        cnt = sum(1 for j in jobs if _passes_posted_within(j, delta, now))
        reasons.append(f"Posted within `{criteria.posted_within}` matches {cnt}/{len(jobs)}")
    if criteria.locations:
        cnt = sum(1 for j in jobs if _location_matches(j.location, criteria.locations))
        reasons.append(f"Location {criteria.locations} matches {cnt}/{len(jobs)}")
    if criteria.companies:
        allowed_c = {c.casefold() for c in criteria.companies}
        cnt = sum(1 for j in jobs if j.company.casefold() in allowed_c)
        reasons.append(f"Company {criteria.companies} matches {cnt}/{len(jobs)}")
    if len(criteria.apply_types) < 4:
        allowed_t = {t.casefold() for t in criteria.apply_types}
        cnt = sum(1 for j in jobs if j.apply_type.casefold() in allowed_t)
        reasons.append(f"Application type filter matches {cnt}/{len(jobs)}")
    if criteria.score_min > min_threshold_exclusive or criteria.score_max < 100.0:
        cnt = sum(
            1
            for j in jobs
            if criteria.score_min <= j.match_score <= criteria.score_max
        )
        reasons.append(
            f"Score {criteria.score_min:.0f}–{criteria.score_max:.0f}% matches {cnt}/{len(jobs)}"
        )
    return reasons


def split_jobs_by_apply_type(jobs: Sequence[Job]) -> dict[str, list[Job]]:
    """Group filtered jobs into direct, bot, external, and unknown buckets."""
    buckets: dict[str, list[Job]] = {
        "direct": [],
        "bot": [],
        "external": [],
        "unknown": [],
    }
    for job in jobs:
        key = job.apply_type if job.apply_type in buckets else "unknown"
        buckets[key].append(job)
    return buckets


def jobs_to_dataframe(jobs: Sequence[Job]) -> pd.DataFrame:
    """Convert matched jobs to a display DataFrame with all required UI columns."""
    rows: list[dict[str, object]] = []
    for job in jobs:
        rows.append(
            {
                "Company": job.company,
                "Job Title": job.title,
                "Match Score %": round(float(job.match_score), 1),
                "Posted Date": job.posted_date or "",
                "Posted Time": format_posted_time_display(job),
                "Location": job.location or "",
                "Experience": job.experience_text or "",
                "Job Link": job.job_url,
                "Application Type": APPLY_TYPE_LABELS.get(job.apply_type, "Unknown"),
                "Score Breakdown": format_score_breakdown(job.score_breakdown_json or {}),
            }
        )
    return pd.DataFrame(
        rows,
        columns=[
            "Company",
            "Job Title",
            "Match Score %",
            "Posted Date",
            "Posted Time",
            "Location",
            "Experience",
            "Job Link",
            "Application Type",
            "Score Breakdown",
        ],
    )

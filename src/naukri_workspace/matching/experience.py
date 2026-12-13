"""Experience text parser and minimum-bound hard filter."""

from __future__ import annotations

import re

from pydantic import BaseModel

_RANGE_RE = re.compile(
    r"(?i)(\d+(?:\.\d+)?)\s*(?:-|–|—|to)\s*(\d+(?:\.\d+)?)\s*(?:years?|yrs?)?"
)
_UPTO_RE = re.compile(r"(?i)(?:up\s*to|upto|max(?:imum)?)\s*(\d+(?:\.\d+)?)\s*(?:years?|yrs?)?")
_PLUS_RE = re.compile(r"(?i)(\d+(?:\.\d+)?)\s*\+\s*(?:years?|yrs?)?")
_SINGLE_RE = re.compile(r"(?i)(\d+(?:\.\d+)?)\s*(?:years?|yrs?)")


class ExperienceRange(BaseModel):
    """Parsed minimum and maximum required experience in years."""

    min_years: float | None = None
    max_years: float | None = None
    raw_text: str = ""


def parse_experience_range(text: str | None) -> ExperienceRange:
    """Parse Naukri experience strings such as '0-2 Yrs', '3-5 Yrs', 'Fresher', or '2+ Yrs'."""
    raw = (text or "").strip()
    if not raw:
        return ExperienceRange(min_years=None, max_years=None, raw_text="")

    lowered = raw.casefold()
    if "fresher" in lowered:
        range_match = _RANGE_RE.search(raw)
        if range_match:
            return ExperienceRange(
                min_years=float(range_match.group(1)),
                max_years=float(range_match.group(2)),
                raw_text=raw,
            )
        return ExperienceRange(min_years=0.0, max_years=0.5, raw_text=raw)

    range_match = _RANGE_RE.search(raw)
    if range_match:
        low = float(range_match.group(1))
        high = float(range_match.group(2))
        if high < low:
            low, high = high, low
        return ExperienceRange(min_years=low, max_years=high, raw_text=raw)

    upto_match = _UPTO_RE.search(raw)
    if upto_match:
        return ExperienceRange(min_years=0.0, max_years=float(upto_match.group(1)), raw_text=raw)

    plus_match = _PLUS_RE.search(raw)
    if plus_match:
        return ExperienceRange(min_years=float(plus_match.group(1)), max_years=None, raw_text=raw)

    single_match = _SINGLE_RE.search(raw)
    if single_match:
        val = float(single_match.group(1))
        return ExperienceRange(min_years=val, max_years=val, raw_text=raw)

    return ExperienceRange(min_years=None, max_years=None, raw_text=raw)


def passes_experience_filter(
    exp_range: ExperienceRange,
    candidate_max_experience_years: float,
) -> bool:
    """Reject jobs whose minimum required experience exceeds candidate_max_experience_years."""
    if exp_range.min_years is None:
        return True
    return exp_range.min_years <= candidate_max_experience_years

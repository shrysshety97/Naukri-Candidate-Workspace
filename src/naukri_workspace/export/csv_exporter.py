"""CSV exporters for the currently filtered view and combined multi-type view."""

from __future__ import annotations

from collections.abc import Sequence

import pandas as pd

from naukri_workspace.db.models import Job
from naukri_workspace.ui.filtering import APPLY_TYPE_LABELS, format_posted_time_display


def _assert_candidate(jobs: Sequence[Job], candidate_id: str | None) -> None:
    if candidate_id is None:
        return
    for job in jobs:
        if job.candidate_id != candidate_id:
            raise ValueError(
                f"Export isolation violation: job {job.id} belongs to '{job.candidate_id}', "
                f"expected '{candidate_id}'."
            )


def export_filtered_csv_bytes(
    jobs: Sequence[Job],
    *,
    candidate_id: str | None = None,
    view_apply_type: str | None = None,
) -> bytes:
    """Serialize the currently filtered view (optionally scoped to one tab) to UTF-8 CSV."""
    _assert_candidate(jobs, candidate_id)
    scoped = [
        job
        for job in jobs
        if view_apply_type is None or job.apply_type == view_apply_type
    ]
    scoped.sort(key=lambda j: (-float(j.match_score), j.id))

    rows = [
        {
            "Company": job.company,
            "Job Title": job.title,
            "Match Score %": round(float(job.match_score), 1),
            "Posted Date": job.posted_date or "",
            "Posted Time": format_posted_time_display(job),
            "Location": job.location or "",
            "Experience": job.experience_text or "",
            "Job Link": job.job_url,
        }
        for job in scoped
    ]
    df = pd.DataFrame(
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
        ],
    )
    return df.to_csv(index=False).encode("utf-8")


def export_combined_csv_bytes(
    jobs: Sequence[Job],
    *,
    candidate_id: str | None = None,
) -> bytes:
    """Serialize all filtered jobs across apply types with an Application Type column."""
    _assert_candidate(jobs, candidate_id)
    ordered = sorted(jobs, key=lambda j: (-float(j.match_score), j.id))
    rows = [
        {
            "Company": job.company,
            "Job Title": job.title,
            "Match Score %": round(float(job.match_score), 1),
            "Posted Date": job.posted_date or "",
            "Posted Time": format_posted_time_display(job),
            "Location": job.location or "",
            "Experience": job.experience_text or "",
            "Application Type": APPLY_TYPE_LABELS.get(job.apply_type, "Unknown"),
            "Job Link": job.job_url,
        }
        for job in ordered
    ]
    df = pd.DataFrame(
        rows,
        columns=[
            "Company",
            "Job Title",
            "Match Score %",
            "Posted Date",
            "Posted Time",
            "Location",
            "Experience",
            "Application Type",
            "Job Link",
        ],
    )
    return df.to_csv(index=False).encode("utf-8")

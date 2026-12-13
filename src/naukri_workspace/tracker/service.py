"""Application tracker operations (manual recording, status updates, metrics)."""

from __future__ import annotations

from datetime import UTC, date, datetime

from pydantic import BaseModel

from naukri_workspace.db.models import Application, Job, utcnow
from naukri_workspace.db.repository import WorkspaceRepository
from naukri_workspace.tracker.reminders import DEFAULT_FOLLOW_UP_DAYS, compute_follow_up_date

APPLICATION_STATUSES: tuple[str, ...] = (
    "applied",
    "viewed",
    "shortlisted",
    "rejected",
    "no response",
)


class TrackerMetrics(BaseModel):
    """Summary counts displayed in Section 1 metrics row."""

    applied: int = 0
    viewed: int = 0
    shortlisted: int = 0
    rejected: int = 0
    no_response: int = 0
    follow_ups_due: int = 0
    overdue_count: int = 0
    total: int = 0


def mark_job_as_applied(
    repo: WorkspaceRepository,
    candidate_id: str,
    job: Job,
    *,
    follow_up_days: int = DEFAULT_FOLLOW_UP_DAYS,
    applied_at: datetime | None = None,
    notes: str = "",
) -> tuple[Application, bool]:
    """Record a single job as manually applied by this candidate.

    Never interacts with Naukri to submit an application.
    """
    if job.candidate_id != candidate_id:
        raise ValueError(
            f"Job {job.id} belongs to '{job.candidate_id}', not '{candidate_id}'."
        )
    applied_ts = applied_at or utcnow()
    follow_up_dt = compute_follow_up_date(applied_ts, follow_up_days)
    return repo.create_or_get_application(
        candidate_id,
        source_job_id=job.source_job_id,
        company=job.company,
        role=job.title,
        job_url=job.job_url,
        job_id=job.id,
        applied_at=applied_ts,
        status="applied",
        follow_up_date=follow_up_dt,
        source="manual",
        notes=notes or "Marked as applied manually",
    )


def update_application_status_manual(
    repo: WorkspaceRepository,
    candidate_id: str,
    application_id: int,
    *,
    new_status: str,
    follow_up_date: date | None = None,
    notes: str | None = None,
) -> Application:
    """Manually update an application's status and record an audit status_history row."""
    clean_status = new_status.strip().casefold()
    if clean_status not in APPLICATION_STATUSES:
        raise ValueError(
            f"Invalid application status '{new_status}'. "
            f"Expected one of: {', '.join(APPLICATION_STATUSES)}"
        )
    return repo.update_application(
        candidate_id,
        application_id,
        new_status=clean_status,
        follow_up_date=follow_up_date,
        notes=notes,
        source="manual",
        history_note="Updated manually in dashboard",
    )


def compute_tracker_metrics(
    repo: WorkspaceRepository,
    candidate_id: str,
    *,
    as_of_date: date | None = None,
) -> TrackerMetrics:
    """Compute Section 1 KPI metrics scoped strictly to ``candidate_id``."""
    today = as_of_date or datetime.now(UTC).date()
    apps = repo.list_applications(candidate_id)
    follow_ups = repo.list_follow_ups(candidate_id, status="pending")

    counts = {s: 0 for s in APPLICATION_STATUSES}
    for app in apps:
        counts[app.status] = counts.get(app.status, 0) + 1

    due_today_or_overdue = [fu for fu in follow_ups if fu.due_date <= today]
    overdue = [fu for fu in follow_ups if fu.due_date < today]

    return TrackerMetrics(
        applied=counts["applied"],
        viewed=counts["viewed"],
        shortlisted=counts["shortlisted"],
        rejected=counts["rejected"],
        no_response=counts["no response"],
        follow_ups_due=len(due_today_or_overdue),
        overdue_count=len(overdue),
        total=len(apps),
    )

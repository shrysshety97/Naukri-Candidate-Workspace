"""Follow-up date computation and overdue reminder helpers."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Literal

from pydantic import BaseModel

from naukri_workspace.db.repository import WorkspaceRepository

DEFAULT_FOLLOW_UP_DAYS = 7


class ReminderItem(BaseModel):
    """Single follow-up reminder joined with its application metadata."""

    follow_up_id: int
    application_id: int
    company: str
    role: str
    job_url: str
    application_status: str
    due_date: date
    days_overdue: int
    urgency: Literal["overdue", "due_today", "upcoming"]
    follow_up_status: str
    notes: str = ""


def compute_follow_up_date(
    applied_at: datetime | date,
    follow_up_days: int = DEFAULT_FOLLOW_UP_DAYS,
) -> date:
    """Compute default follow-up date ``follow_up_days`` after application date."""
    if follow_up_days < 0:
        raise ValueError("follow_up_days must be non-negative.")
    base_date = applied_at.date() if isinstance(applied_at, datetime) else applied_at
    return base_date + timedelta(days=follow_up_days)


def get_due_and_overdue_reminders(
    repo: WorkspaceRepository,
    candidate_id: str,
    *,
    as_of_date: date | None = None,
    include_upcoming_days: int = 2,
) -> list[ReminderItem]:
    """Return pending follow-ups that are overdue, due today, or due soon for ``candidate_id``."""
    today = as_of_date or datetime.now(UTC).date()
    apps_by_id = {app.id: app for app in repo.list_applications(candidate_id)}
    follow_ups = repo.list_follow_ups(candidate_id, status="pending")

    reminders: list[ReminderItem] = []
    for fu in follow_ups:
        app = apps_by_id.get(fu.application_id)
        if app is None:
            continue
        delta_days = (today - fu.due_date).days
        if delta_days > 0:
            urgency: Literal["overdue", "due_today", "upcoming"] = "overdue"
        elif delta_days == 0:
            urgency = "due_today"
        elif (fu.due_date - today).days <= include_upcoming_days:
            urgency = "upcoming"
        else:
            continue

        reminders.append(
            ReminderItem(
                follow_up_id=fu.id,
                application_id=app.id,
                company=app.company,
                role=app.role,
                job_url=app.job_url,
                application_status=app.status,
                due_date=fu.due_date,
                days_overdue=delta_days,
                urgency=urgency,
                follow_up_status=fu.status,
                notes=fu.notes,
            )
        )

    reminders.sort(key=lambda item: (item.due_date, item.follow_up_id))
    return reminders


def mark_follow_up_completed(
    repo: WorkspaceRepository,
    candidate_id: str,
    follow_up_id: int,
    *,
    note: str = "Completed follow-up",
) -> None:
    """Mark a candidate's pending follow-up reminder as completed."""
    repo.set_follow_up_status(
        candidate_id,
        follow_up_id,
        status="completed",
        notes=note,
    )


def snooze_follow_up(
    repo: WorkspaceRepository,
    candidate_id: str,
    follow_up_id: int,
    *,
    snooze_days: int = 3,
    from_date: date | None = None,
) -> date:
    """Push a pending follow-up reminder forward by ``snooze_days``."""
    base = from_date or datetime.now(UTC).date()
    next_date = base + timedelta(days=max(1, snooze_days))
    repo.set_follow_up_status(
        candidate_id,
        follow_up_id,
        status="pending",
        new_due_date=next_date,
        notes=f"Snoozed to {next_date.isoformat()}",
    )
    return next_date

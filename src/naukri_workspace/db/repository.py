"""Candidate-isolated data access layer (every query strictly filters by candidate_id)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.orm import Session, sessionmaker

from naukri_workspace.config.models import CandidateConfig
from naukri_workspace.db.models import (
    Application,
    CandidateState,
    FollowUp,
    Job,
    ResumeProfile,
    Run,
    StatusHistory,
    utcnow,
)
from naukri_workspace.matching import (
    JobMatchInput,
    is_legacy_breakdown,
    score_job_against_candidate,
)
from naukri_workspace.resume.models import ParsedResume


def _require_candidate_id(candidate_id: str) -> str:
    clean = (candidate_id or "").strip()
    if not clean:
        raise ValueError("candidate_id is required for every database operation.")
    return clean


class WorkspaceRepository:
    """Repository enforcing strict candidate_id isolation across every query and mutation."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def session(self) -> Session:
        return self._session_factory()

    # ------------------------------------------------------------------
    # Candidate State
    # ------------------------------------------------------------------
    def get_candidate_state(self, candidate_id: str) -> CandidateState | None:
        cid = _require_candidate_id(candidate_id)
        with self.session() as db:
            stmt = select(CandidateState).where(CandidateState.candidate_id == cid)
            return db.scalar(stmt)

    def upsert_candidate_state(
        self,
        candidate_id: str,
        *,
        display_name: str | None = None,
        masked_username: str | None = None,
        login_status: str | None = None,
        challenge_screenshot_path: str | None = None,
        clear_challenge_screenshot: bool = False,
        last_login_at: datetime | None = None,
        last_sync_at: datetime | None = None,
        consecutive_blocks: int | None = None,
        backoff_remaining_cycles: int | None = None,
    ) -> CandidateState:
        cid = _require_candidate_id(candidate_id)
        with self.session() as db:
            state = db.scalar(select(CandidateState).where(CandidateState.candidate_id == cid))
            if state is None:
                state = CandidateState(candidate_id=cid)
                db.add(state)
            if display_name is not None:
                state.display_name = display_name
            if masked_username is not None:
                state.masked_username = masked_username
            if login_status is not None:
                state.login_status = login_status
            if clear_challenge_screenshot:
                state.challenge_screenshot_path = None
            elif challenge_screenshot_path is not None:
                state.challenge_screenshot_path = challenge_screenshot_path
            if last_login_at is not None:
                state.last_login_at = last_login_at
            if last_sync_at is not None:
                state.last_sync_at = last_sync_at
            if consecutive_blocks is not None:
                state.consecutive_blocks = consecutive_blocks
            if backoff_remaining_cycles is not None:
                state.backoff_remaining_cycles = backoff_remaining_cycles
            state.updated_at = utcnow()
            db.commit()
            db.refresh(state)
            return state

    # ------------------------------------------------------------------
    # Resume Profiles
    # ------------------------------------------------------------------
    def get_resume_profile(self, candidate_id: str) -> ResumeProfile | None:
        cid = _require_candidate_id(candidate_id)
        with self.session() as db:
            stmt = select(ResumeProfile).where(ResumeProfile.candidate_id == cid)
            return db.scalar(stmt)

    def upsert_resume_profile(self, parsed: ParsedResume) -> ResumeProfile:
        cid = _require_candidate_id(parsed.candidate_id)
        with self.session() as db:
            row = db.scalar(select(ResumeProfile).where(ResumeProfile.candidate_id == cid))
            if row is None:
                row = ResumeProfile(
                    candidate_id=cid,
                    file_path=parsed.file_path,
                    file_name=parsed.file_name,
                    file_mtime=parsed.file_mtime,
                    raw_text=parsed.raw_text,
                    raw_text_hash=parsed.raw_text_hash,
                    skills_json=list(parsed.skills),
                    education_json=list(parsed.education),
                    experience_years=float(parsed.experience_years),
                    titles_json=list(parsed.titles),
                    parsed_at=parsed.parsed_at,
                )
                db.add(row)
            else:
                row.file_path = parsed.file_path
                row.file_name = parsed.file_name
                row.file_mtime = parsed.file_mtime
                row.raw_text = parsed.raw_text
                row.raw_text_hash = parsed.raw_text_hash
                row.skills_json = list(parsed.skills)
                row.education_json = list(parsed.education)
                row.experience_years = float(parsed.experience_years)
                row.titles_json = list(parsed.titles)
                row.parsed_at = parsed.parsed_at
            db.commit()
            db.refresh(row)
            return row

    # ------------------------------------------------------------------
    # Runs
    # ------------------------------------------------------------------
    def create_run(self, candidate_id: str, run_type: str) -> Run:
        cid = _require_candidate_id(candidate_id)
        with self.session() as db:
            run = Run(candidate_id=cid, run_type=run_type, status="running", started_at=utcnow())
            db.add(run)
            db.commit()
            db.refresh(run)
            return run

    def finish_run(
        self,
        candidate_id: str,
        run_id: int,
        *,
        status: str,
        items_processed: int = 0,
        error_message: str | None = None,
        screenshot_path: str | None = None,
    ) -> Run:
        cid = _require_candidate_id(candidate_id)
        with self.session() as db:
            run = db.scalar(select(Run).where(Run.id == run_id, Run.candidate_id == cid))
            if run is None:
                raise ValueError(f"Run {run_id} not found for candidate '{cid}'.")
            run.status = status
            run.items_processed = items_processed
            run.error_message = error_message
            run.screenshot_path = screenshot_path
            run.finished_at = utcnow()
            db.commit()
            db.refresh(run)
            return run

    def list_runs(self, candidate_id: str, *, limit: int = 20) -> list[Run]:
        cid = _require_candidate_id(candidate_id)
        with self.session() as db:
            stmt = (
                select(Run)
                .where(Run.candidate_id == cid)
                .order_by(Run.started_at.desc(), Run.id.desc())
                .limit(limit)
            )
            return list(db.scalars(stmt))

    # ------------------------------------------------------------------
    # Jobs
    # ------------------------------------------------------------------
    def upsert_job(self, candidate_id: str, payload: dict[str, Any]) -> Job:
        cid = _require_candidate_id(candidate_id)
        source_job_id = str(payload["source_job_id"]).strip()
        if not source_job_id:
            raise ValueError("source_job_id is required.")

        with self.session() as db:
            existing = db.scalar(
                select(Job).where(
                    Job.candidate_id == cid,
                    Job.source_job_id == source_job_id,
                )
            )
            if existing is None:
                job = Job(candidate_id=cid, source_job_id=source_job_id)
                db.add(job)
            else:
                job = existing

            job.title = str(payload["title"])
            job.company = str(payload["company"])
            job.location = str(payload.get("location", ""))
            job.experience_text = str(payload.get("experience_text", ""))
            job.min_exp_years = payload.get("min_exp_years")
            job.max_exp_years = payload.get("max_exp_years")
            job.skills_json = list(payload.get("skills", []))
            job.description_snippet = str(payload.get("description_snippet", ""))
            job.job_url = str(payload["job_url"])
            job.apply_type = str(payload.get("apply_type", "unknown"))
            job.match_score = float(payload["match_score"])
            job.score_breakdown_json = dict(payload.get("score_breakdown", {}))
            job.posted_date = str(payload.get("posted_date", ""))
            job.posted_time_raw = str(payload.get("posted_time_raw", ""))
            job.posted_time_approx = payload.get("posted_time_approx")
            job.is_posted_time_approx = bool(payload.get("is_posted_time_approx", False))
            job.run_id = payload.get("run_id")
            job.scraped_at = payload.get("scraped_at") or utcnow()

            db.commit()
            db.refresh(job)
            return job

    def list_jobs(
        self,
        candidate_id: str,
        *,
        min_score_exclusive: float | None = None,
        apply_type: str | None = None,
    ) -> list[Job]:
        cid = _require_candidate_id(candidate_id)
        with self.session() as db:
            stmt: Select[tuple[Job]] = select(Job).where(Job.candidate_id == cid)
            if min_score_exclusive is not None:
                stmt = stmt.where(Job.match_score > min_score_exclusive)
            if apply_type is not None:
                stmt = stmt.where(Job.apply_type == apply_type)
            stmt = stmt.order_by(Job.match_score.desc(), Job.id.desc())
            return list(db.scalars(stmt))

    def get_job(self, candidate_id: str, job_id: int) -> Job | None:
        cid = _require_candidate_id(candidate_id)
        with self.session() as db:
            return db.scalar(select(Job).where(Job.candidate_id == cid, Job.id == job_id))

    def delete_job_by_source_id(self, candidate_id: str, source_job_id: str) -> bool:
        """Delete one saved job by source_job_id without disturbing tracked applications."""
        cid = _require_candidate_id(candidate_id)
        clean_source = (source_job_id or "").strip()
        if not clean_source:
            return False
        with self.session() as db:
            job = db.scalar(
                select(Job).where(Job.candidate_id == cid, Job.source_job_id == clean_source)
            )
            if job is None:
                return False
            for app_row in db.scalars(
                select(Application).where(
                    Application.candidate_id == cid,
                    Application.job_id == job.id,
                )
            ):
                app_row.job_id = None
            db.delete(job)
            db.commit()
            return True

    def rescore_candidate_jobs(
        self,
        candidate: CandidateConfig,
        resume: ParsedResume,
        *,
        only_legacy: bool = False,
    ) -> tuple[int, int]:
        """Re-score stored jobs for one candidate using current Designation+Experience rules."""
        cid = _require_candidate_id(candidate.id)
        updated = 0
        removed = 0
        with self.session() as db:
            jobs = list(db.scalars(select(Job).where(Job.candidate_id == cid)))
            for job in jobs:
                if only_legacy and not is_legacy_breakdown(job.score_breakdown_json):
                    continue
                res = score_job_against_candidate(
                    JobMatchInput(
                        title=job.title,
                        company=job.company,
                        location=job.location,
                        experience_text=job.experience_text,
                        skills=list(job.skills_json or []),
                        description_snippet=job.description_snippet,
                    ),
                    resume,
                    candidate,
                )
                if not res.passed_threshold:
                    for app_row in db.scalars(
                        select(Application).where(
                            Application.candidate_id == cid,
                            Application.job_id == job.id,
                        )
                    ):
                        app_row.job_id = None
                    db.delete(job)
                    removed += 1
                    continue

                if (
                    is_legacy_breakdown(job.score_breakdown_json)
                    or abs(job.match_score - res.total_score) > 1e-6
                    or job.score_breakdown_json != res.breakdown
                    or job.min_exp_years != res.experience_range.min_years
                    or job.max_exp_years != res.experience_range.max_years
                ):
                    job.min_exp_years = res.experience_range.min_years
                    job.max_exp_years = res.experience_range.max_years
                    job.match_score = res.total_score
                    job.score_breakdown_json = dict(res.breakdown)
                    updated += 1

            if updated or removed:
                db.commit()
        return updated, removed

    # ------------------------------------------------------------------
    # Applications, Status History & Follow-ups
    # ------------------------------------------------------------------
    def list_applications(self, candidate_id: str) -> list[Application]:
        cid = _require_candidate_id(candidate_id)
        with self.session() as db:
            stmt = (
                select(Application)
                .where(Application.candidate_id == cid)
                .order_by(Application.applied_at.desc(), Application.id.desc())
            )
            return list(db.scalars(stmt))

    def get_application_by_source_id(
        self,
        candidate_id: str,
        source_job_id: str,
    ) -> Application | None:
        cid = _require_candidate_id(candidate_id)
        with self.session() as db:
            return db.scalar(
                select(Application).where(
                    Application.candidate_id == cid,
                    Application.source_job_id == source_job_id,
                )
            )

    def create_or_get_application(
        self,
        candidate_id: str,
        *,
        source_job_id: str,
        company: str,
        role: str,
        job_url: str,
        job_id: int | None = None,
        applied_at: datetime | None = None,
        status: str = "applied",
        follow_up_date: date | None = None,
        source: str = "manual",
        notes: str = "",
    ) -> tuple[Application, bool]:
        cid = _require_candidate_id(candidate_id)
        with self.session() as db:
            existing = db.scalar(
                select(Application).where(
                    Application.candidate_id == cid,
                    Application.source_job_id == source_job_id,
                )
            )
            if existing is not None:
                return existing, False

            applied_ts = applied_at or utcnow()
            app_row = Application(
                candidate_id=cid,
                job_id=job_id,
                source_job_id=source_job_id,
                company=company,
                role=role,
                job_url=job_url,
                applied_at=applied_ts,
                status=status,
                last_status_check_at=applied_ts,
                follow_up_date=follow_up_date,
                notes=notes,
            )
            db.add(app_row)
            db.flush()

            db.add(
                StatusHistory(
                    candidate_id=cid,
                    application_id=app_row.id,
                    old_status=None,
                    new_status=status,
                    source=source,
                    note=notes or "Application recorded",
                    changed_at=applied_ts,
                )
            )

            if follow_up_date is not None:
                db.add(
                    FollowUp(
                        candidate_id=cid,
                        application_id=app_row.id,
                        due_date=follow_up_date,
                        status="pending",
                        notes="Initial follow-up scheduled",
                    )
                )

            db.commit()
            db.refresh(app_row)
            return app_row, True

    def update_application(
        self,
        candidate_id: str,
        application_id: int,
        *,
        new_status: str | None = None,
        follow_up_date: date | None = None,
        notes: str | None = None,
        source: str = "manual",
        history_note: str = "",
        checked_at: datetime | None = None,
    ) -> Application:
        cid = _require_candidate_id(candidate_id)
        with self.session() as db:
            app_row = db.scalar(
                select(Application).where(
                    Application.candidate_id == cid,
                    Application.id == application_id,
                )
            )
            if app_row is None:
                raise ValueError(
                    f"Application {application_id} not found for candidate '{cid}'."
                )

            now_ts = checked_at or utcnow()
            app_row.last_status_check_at = now_ts

            if new_status is not None and new_status != app_row.status:
                old_status = app_row.status
                app_row.status = new_status
                db.add(
                    StatusHistory(
                        candidate_id=cid,
                        application_id=app_row.id,
                        old_status=old_status,
                        new_status=new_status,
                        source=source,
                        note=history_note,
                        changed_at=now_ts,
                    )
                )

            if follow_up_date is not None and follow_up_date != app_row.follow_up_date:
                app_row.follow_up_date = follow_up_date
                pending_follow_up = db.scalar(
                    select(FollowUp)
                    .where(
                        FollowUp.candidate_id == cid,
                        FollowUp.application_id == app_row.id,
                        FollowUp.status == "pending",
                    )
                    .order_by(FollowUp.id.desc())
                )
                if pending_follow_up is not None:
                    pending_follow_up.due_date = follow_up_date
                else:
                    db.add(
                        FollowUp(
                            candidate_id=cid,
                            application_id=app_row.id,
                            due_date=follow_up_date,
                            status="pending",
                            notes="Follow-up updated",
                        )
                    )

            if notes is not None:
                app_row.notes = notes

            app_row.updated_at = now_ts
            db.commit()
            db.refresh(app_row)
            return app_row

    def list_status_history(
        self,
        candidate_id: str,
        *,
        application_id: int | None = None,
    ) -> list[StatusHistory]:
        cid = _require_candidate_id(candidate_id)
        with self.session() as db:
            stmt = select(StatusHistory).where(StatusHistory.candidate_id == cid)
            if application_id is not None:
                stmt = stmt.where(StatusHistory.application_id == application_id)
            stmt = stmt.order_by(StatusHistory.changed_at.desc(), StatusHistory.id.desc())
            return list(db.scalars(stmt))

    def list_follow_ups(
        self,
        candidate_id: str,
        *,
        status: str | None = None,
    ) -> list[FollowUp]:
        cid = _require_candidate_id(candidate_id)
        with self.session() as db:
            stmt = select(FollowUp).where(FollowUp.candidate_id == cid)
            if status is not None:
                stmt = stmt.where(FollowUp.status == status)
            stmt = stmt.order_by(FollowUp.due_date.asc(), FollowUp.id.asc())
            return list(db.scalars(stmt))

    def set_follow_up_status(
        self,
        candidate_id: str,
        follow_up_id: int,
        *,
        status: str,
        new_due_date: date | None = None,
        notes: str | None = None,
    ) -> FollowUp:
        cid = _require_candidate_id(candidate_id)
        with self.session() as db:
            row = db.scalar(
                select(FollowUp).where(
                    FollowUp.candidate_id == cid,
                    FollowUp.id == follow_up_id,
                )
            )
            if row is None:
                raise ValueError(
                    f"FollowUp {follow_up_id} not found for candidate '{cid}'."
                )
            row.status = status
            if status == "completed":
                row.completed_at = utcnow()
            if new_due_date is not None:
                row.due_date = new_due_date
                app_row = db.scalar(
                    select(Application).where(
                        Application.candidate_id == cid,
                        Application.id == row.application_id,
                    )
                )
                if app_row is not None:
                    app_row.follow_up_date = new_due_date
            if notes is not None:
                row.notes = notes
            row.updated_at = utcnow()
            db.commit()
            db.refresh(row)
            return row

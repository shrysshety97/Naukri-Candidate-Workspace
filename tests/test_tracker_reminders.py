"""Tests for application tracking, status history audit log, Naukri sync, and reminders."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

from naukri_workspace.config import CandidateConfig, ensure_candidate_dirs
from naukri_workspace.db import (
    WorkspaceRepository,
    create_db_engine,
    create_session_factory,
    init_db,
)
from naukri_workspace.naukri import CandidateBrowserManager, sync_applied_jobs
from naukri_workspace.tracker import (
    compute_follow_up_date,
    compute_tracker_metrics,
    get_due_and_overdue_reminders,
    mark_follow_up_completed,
    mark_job_as_applied,
    snooze_follow_up,
    update_application_status_manual,
)
from tests.fixtures.mock_naukri_server import MockNaukriServer

FIXTURE_HTML_DIR = Path(__file__).resolve().parent / "fixtures" / "html"


def _candidate(cid: str = "cand_001") -> CandidateConfig:
    return CandidateConfig.model_validate(
        {
            "id": cid,
            "display_name": f"Candidate {cid}",
            "enabled": True,
            "resume_dir": f"data/candidates/{cid}/",
            "naukri": {"username": f"{cid}@example.com", "password_env": "PWD"},
            "preferences": {
                "target_roles": ["Python Developer"],
                "locations": ["Bengaluru"],
                "max_experience_years": 1,
                "min_match_score": 40,
            },
        }
    )


def test_follow_up_due_dates_and_overdue_highlighting(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{(tmp_path / 'reminders.db').as_posix()}")
    init_db(engine)
    repo = WorkspaceRepository(create_session_factory(engine))

    applied_dt = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
    assert compute_follow_up_date(applied_dt, 7) == date(2026, 11, 27)
    assert compute_follow_up_date(applied_dt, 10) == date(2026, 11, 30)

    job_overdue = repo.upsert_job(
        "cand_001",
        {
            "source_job_id": "101",
            "title": "Python Developer",
            "company": "OldCo",
            "job_url": "https://naukri.example/101",
            "apply_type": "direct",
            "match_score": 80.0,
        },
    )
    job_today = repo.upsert_job(
        "cand_001",
        {
            "source_job_id": "102",
            "title": "Backend Engineer",
            "company": "TodayCo",
            "job_url": "https://naukri.example/102",
            "apply_type": "bot",
            "match_score": 78.0,
        },
    )
    job_other = repo.upsert_job(
        "cand_002",
        {
            "source_job_id": "103",
            "title": "Data Analyst",
            "company": "OtherCo",
            "job_url": "https://naukri.example/103",
            "apply_type": "direct",
            "match_score": 75.0,
        },
    )

    app1, created1 = mark_job_as_applied(
        repo,
        "cand_001",
        job_overdue,
        follow_up_days=7,
        applied_at=datetime(2026, 11, 20, 9, 0, tzinfo=UTC),
    )
    app2, _ = mark_job_as_applied(
        repo,
        "cand_001",
        job_today,
        follow_up_days=7,
        applied_at=datetime(2026, 11, 26, 9, 0, tzinfo=UTC),
    )
    mark_job_as_applied(
        repo,
        "cand_002",
        job_other,
        follow_up_days=7,
        applied_at=datetime(2026, 11, 18, 9, 0, tzinfo=UTC),
    )
    assert created1 is True
    assert app1.follow_up_date == date(2026, 11, 27)
    assert app2.follow_up_date == date(2026, 12, 3)

    as_of = date(2026, 12, 3)
    reminders = get_due_and_overdue_reminders(repo, "cand_001", as_of_date=as_of)
    assert len(reminders) == 2
    assert reminders[0].company == "OldCo"
    assert reminders[0].urgency == "overdue"
    assert reminders[0].days_overdue == 6
    assert reminders[1].company == "TodayCo"
    assert reminders[1].urgency == "due_today"
    assert reminders[1].days_overdue == 0

    metrics = compute_tracker_metrics(repo, "cand_001", as_of_date=as_of)
    assert metrics.applied == 2
    assert metrics.follow_ups_due == 2
    assert metrics.overdue_count == 1

    # Snooze overdue item and complete today's item
    snooze_follow_up(repo, "cand_001", reminders[0].follow_up_id, snooze_days=5, from_date=as_of)
    mark_follow_up_completed(repo, "cand_001", reminders[1].follow_up_id)

    after_reminders = get_due_and_overdue_reminders(
        repo,
        "cand_001",
        as_of_date=as_of,
        include_upcoming_days=0,
    )
    assert after_reminders == []
    # Candidate 2's reminders remain completely isolated
    cand2_reminders = get_due_and_overdue_reminders(repo, "cand_002", as_of_date=as_of)
    assert len(cand2_reminders) == 1
    assert cand2_reminders[0].company == "OtherCo"

    engine.dispose()


def test_sync_applied_jobs_and_manual_updates_record_status_history(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{(tmp_path / 'sync.db').as_posix()}")
    init_db(engine)
    repo = WorkspaceRepository(create_session_factory(engine))

    cand = _candidate("cand_001")
    paths = ensure_candidate_dirs(cand, tmp_path)

    job101 = repo.upsert_job(
        "cand_001",
        {
            "source_job_id": "101",
            "title": "Junior Python Developer",
            "company": "CloudScale India",
            "job_url": "https://naukri.example/job-listings-101",
            "apply_type": "direct",
            "match_score": 88.0,
        },
    )
    app101, _ = mark_job_as_applied(repo, "cand_001", job101)
    assert app101.status == "applied"

    manager = CandidateBrowserManager(headless=True, delay_min_sec=0.0, delay_max_sec=0.0)
    try:
        with MockNaukriServer() as server:
            server.state.applied_jobs_html = (FIXTURE_HTML_DIR / "applied_jobs.html").read_text(
                encoding="utf-8"
            )
            # Simulate logged-in cookie in persistent profile before sync
            def _seed_cookie() -> None:
                page = manager.open_candidate_page(
                    cand.id,
                    paths.browser_profile_dir,
                    headless=True,
                )
                page.goto(f"{server.base_url}/nlogin/login", wait_until="domcontentloaded")
                page.fill("#usernameField", "cand_001@example.com")
                page.fill("#passwordField", "demo")
                page.click("button[type='submit']")
                page.wait_for_load_state("domcontentloaded")

            manager.run_task(_seed_cookie)
            repo.upsert_candidate_state("cand_001", login_status="logged_in")

            sync_res = sync_applied_jobs(
                manager,
                cand,
                paths,
                repo,
                base_url=server.base_url,
                headless=True,
            )
            assert sync_res.status == "success"
            assert sync_res.rows_found == 3
            assert sync_res.statuses_updated == 1  # 101 moved applied -> viewed
            assert sync_res.applications_created == 2  # 102 shortlisted, 777 rejected

            apps = {a.source_job_id: a for a in repo.list_applications("cand_001")}
            assert apps["101"].status == "viewed"
            assert apps["102"].status == "shortlisted"
            assert apps["777"].status == "rejected"

            # Manual status edit appends to status_history
            updated = update_application_status_manual(
                repo,
                "cand_001",
                apps["101"].id,
                new_status="shortlisted",
            )
            assert updated.status == "shortlisted"
            history = repo.list_status_history("cand_001", application_id=apps["101"].id)
            assert [h.new_status for h in history] == ["shortlisted", "viewed", "applied"]
            assert [h.source for h in history] == ["manual", "naukri_sync", "manual"]
    finally:
        manager.shutdown()
        engine.dispose()

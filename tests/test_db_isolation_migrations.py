"""Tests for Alembic migrations, database persistence, and candidate_id isolation."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect

from naukri_workspace.config import CandidateConfig
from naukri_workspace.db import (
    WorkspaceRepository,
    create_db_engine,
    create_session_factory,
)
from naukri_workspace.resume import ParsedResume


def test_alembic_upgrade_creates_all_expected_tables(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_file = tmp_path / "migrated.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    project_root = Path(__file__).resolve().parents[1]
    alembic_ini = project_root / "alembic.ini"

    monkeypatch.setenv("DATABASE_URL", db_url)
    cfg = Config(str(alembic_ini))
    cfg.set_main_option("script_location", str(project_root / "alembic"))
    command.upgrade(cfg, "head")

    engine = create_db_engine(db_url)
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    expected = {
        "candidates_state",
        "resume_profiles",
        "runs",
        "jobs",
        "applications",
        "status_history",
        "follow_ups",
    }
    assert expected.issubset(tables)
    for tbl in expected:
        col_names = {col["name"] for col in inspector.get_columns(tbl)}
        assert "candidate_id" in col_names
    engine.dispose()


def test_strict_candidate_isolation_and_unique_job_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_file = tmp_path / "isolation.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    project_root = Path(__file__).resolve().parents[1]
    monkeypatch.setenv("DATABASE_URL", db_url)
    cfg = Config(str(project_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(project_root / "alembic"))
    command.upgrade(cfg, "head")

    engine = create_db_engine(db_url)
    repo = WorkspaceRepository(create_session_factory(engine))

    # Candidate A and Candidate B share identical source_job_id without conflict
    repo.upsert_candidate_state("cand_a", display_name="Alice", login_status="logged_in")
    repo.upsert_candidate_state("cand_b", display_name="Bob", login_status="session_expired")

    repo.upsert_resume_profile(
        ParsedResume(
            candidate_id="cand_a",
            file_path="a.pdf",
            file_name="a.pdf",
            file_mtime=100.0,
            raw_text="Python FastAPI",
            raw_text_hash="hash_a",
            skills=["Python"],
            education=["B.Tech"],
            experience_years=1.0,
            titles=["Python Developer"],
        )
    )
    repo.upsert_resume_profile(
        ParsedResume(
            candidate_id="cand_b",
            file_path="b.pdf",
            file_name="b.pdf",
            file_mtime=200.0,
            raw_text="SQL Power BI",
            raw_text_hash="hash_b",
            skills=["SQL"],
            education=["B.Sc"],
            experience_years=0.5,
            titles=["Data Analyst"],
        )
    )

    run_a = repo.create_run("cand_a", "collect")
    repo.finish_run("cand_a", run_a.id, status="success", items_processed=1)

    job_a = repo.upsert_job(
        "cand_a",
        {
            "source_job_id": "JOB-100",
            "title": "Python Engineer",
            "company": "Acme Corp",
            "job_url": "https://naukri.example/job/100",
            "apply_type": "direct",
            "match_score": 82.0,
            "score_breakdown": {"skills": 35.0},
            "run_id": run_a.id,
        },
    )
    job_b = repo.upsert_job(
        "cand_b",
        {
            "source_job_id": "JOB-100",
            "title": "Python Engineer",
            "company": "Acme Corp",
            "job_url": "https://naukri.example/job/100",
            "apply_type": "bot",
            "match_score": 55.0,
            "score_breakdown": {"skills": 20.0},
        },
    )
    assert job_a.id != job_b.id

    # Upserting same source_job_id for cand_a updates existing row cleanly
    job_a_updated = repo.upsert_job(
        "cand_a",
        {
            "source_job_id": "JOB-100",
            "title": "Python Engineer",
            "company": "Acme Corp",
            "job_url": "https://naukri.example/job/100",
            "apply_type": "direct",
            "match_score": 88.0,
            "score_breakdown": {"skills": 38.0},
        },
    )
    assert job_a_updated.id == job_a.id
    assert len(repo.list_jobs("cand_a")) == 1
    assert repo.list_jobs("cand_a")[0].match_score == 88.0
    assert len(repo.list_jobs("cand_b")) == 1
    assert repo.list_jobs("cand_b")[0].match_score == 55.0

    # Applications, status history, follow_ups, runs stay isolated
    app_a, created = repo.create_or_get_application(
        "cand_a",
        source_job_id="JOB-100",
        company="Acme Corp",
        role="Python Engineer",
        job_url="https://naukri.example/job/100",
        job_id=job_a.id,
        follow_up_date=date(2026, 12, 10),
    )
    assert created is True
    repo.update_application("cand_a", app_a.id, new_status="viewed", source="naukri_sync")

    assert len(repo.list_applications("cand_a")) == 1
    assert len(repo.list_applications("cand_b")) == 0
    assert len(repo.list_status_history("cand_a")) == 2
    assert len(repo.list_status_history("cand_b")) == 0
    assert len(repo.list_follow_ups("cand_a")) == 1
    assert len(repo.list_follow_ups("cand_b")) == 0
    assert len(repo.list_runs("cand_a")) == 1
    assert len(repo.list_runs("cand_b")) == 0
    assert repo.get_resume_profile("cand_a").file_name == "a.pdf"
    assert repo.get_resume_profile("cand_b").file_name == "b.pdf"
    assert repo.get_candidate_state("cand_a").login_status == "logged_in"
    assert repo.get_candidate_state("cand_b").login_status == "session_expired"

    with pytest.raises(ValueError, match="candidate_id"):
        repo.list_jobs("")
    with pytest.raises(ValueError, match="not found"):
        repo.update_application("cand_b", app_a.id, new_status="rejected")

    engine.dispose()


def test_rescore_candidate_jobs_migrates_legacy_rows_isolated(tmp_path: Path) -> None:
    db_file = tmp_path / "rescore.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    engine = create_db_engine(db_url)
    from naukri_workspace.db import init_db

    init_db(engine)
    repo = WorkspaceRepository(create_session_factory(engine))

    cand_a = CandidateConfig.model_validate(
        {
            "id": "cand_a",
            "display_name": "Alice",
            "enabled": True,
            "resume_dir": str(tmp_path / "cand_a"),
            "naukri": {"username": "alice@example.com", "password_env": "ALICE_PWD"},
            "preferences": {
                "target_roles": ["Senior DevOps Engineer"],
                "locations": ["Bengaluru"],
                "max_experience_years": 5,
                "min_match_score": 40,
            },
        }
    )
    resume_a = ParsedResume(
        candidate_id="cand_a",
        file_path="a.pdf",
        file_name="a.pdf",
        file_mtime=100.0,
        raw_text="Senior DevOps Engineer 5+ years of experience",
        raw_text_hash="hash_a",
        skills=["AWS"],
        education=["B.Tech"],
        experience_years=5.0,
        titles=["Senior DevOps Engineer"],
    )

    repo.upsert_job(
        "cand_a",
        {
            "source_job_id": "PASS_JOB",
            "title": "Senior Devops Engineer",
            "company": "Quest Global",
            "experience_text": "3 - 8 years",
            "job_url": "https://naukri.example/1",
            "apply_type": "direct",
            "match_score": 79.25,
            "score_breakdown": {"skills_overlap": 21.82, "experience_fit": 15.0},
        },
    )
    stale_drop = repo.upsert_job(
        "cand_a",
        {
            "source_job_id": "DROP_JOB",
            "title": "SENIOR DATA SCIENTIST - Python",
            "company": "OtherCo",
            "experience_text": "5 - 8 years",
            "job_url": "https://naukri.example/2",
            "apply_type": "direct",
            "match_score": 40.6,
            "score_breakdown": {"skills_overlap": 3.5, "experience_fit": 15.0},
        },
    )
    repo.create_or_get_application(
        "cand_a",
        source_job_id="DROP_JOB",
        company="OtherCo",
        role="SENIOR DATA SCIENTIST - Python",
        job_url="https://naukri.example/2",
        job_id=stale_drop.id,
    )
    # Candidate B's row must stay untouched
    repo.upsert_job(
        "cand_b",
        {
            "source_job_id": "B_JOB",
            "title": "Python Developer",
            "company": "BCorp",
            "experience_text": "0 - 2 years",
            "job_url": "https://naukri.example/3",
            "apply_type": "direct",
            "match_score": 81.0,
            "score_breakdown": {"skills_overlap": 35.0},
        },
    )

    updated, removed = repo.rescore_candidate_jobs(cand_a, resume_a)
    assert updated == 1
    assert removed == 1

    remaining_a = repo.list_jobs("cand_a")
    assert len(remaining_a) == 1
    assert remaining_a[0].source_job_id == "PASS_JOB"
    assert remaining_a[0].match_score == 100.0
    assert remaining_a[0].score_breakdown_json["designation_match"] == 70.0
    assert remaining_a[0].score_breakdown_json["experience_fit"] == 30.0
    assert len(repo.list_applications("cand_a")) == 1

    remaining_b = repo.list_jobs("cand_b")
    assert len(remaining_b) == 1
    assert remaining_b[0].match_score == 81.0

    engine.dispose()

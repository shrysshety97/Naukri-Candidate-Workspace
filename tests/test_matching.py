"""Tests for experience hard filter, rescaled TF-IDF scoring, and threshold boundary."""

from __future__ import annotations

import pytest

from naukri_workspace.config import CandidateConfig
from naukri_workspace.matching import (
    JobMatchInput,
    format_score_breakdown,
    parse_experience_range,
    passes_experience_filter,
    score_job_against_candidate,
)
from naukri_workspace.resume import ParsedResume


def _sample_candidate(max_exp: float = 1.0, min_score: float = 40.0) -> CandidateConfig:
    return CandidateConfig.model_validate(
        {
            "id": "cand_001",
            "display_name": "Aarav Sharma",
            "enabled": True,
            "resume_dir": "data/candidates/cand_001/",
            "naukri": {
                "username": "aarav@example.com",
                "password_env": "CAND_001_PWD",
            },
            "preferences": {
                "target_roles": ["Python Developer", "Backend Engineer"],
                "locations": ["Bengaluru"],
                "max_experience_years": max_exp,
                "min_match_score": min_score,
            },
        }
    )


def _sample_resume() -> ParsedResume:
    return ParsedResume(
        candidate_id="cand_001",
        file_path="resume.pdf",
        file_name="resume.pdf",
        file_mtime=1000.0,
        raw_text=(
            "Aarav Sharma Python Developer Backend Engineer with 1 year of experience "
            "building REST API services in FastAPI, PostgreSQL, Docker, Pytest, Git, SQL."
        ),
        raw_text_hash="hash1",
        skills=["Python", "FastAPI", "PostgreSQL", "Docker", "Pytest", "Git", "SQL", "REST API"],
        education=["B.Tech Computer Science"],
        experience_years=1.0,
        titles=["Python Developer", "Backend Engineer"],
    )


@pytest.mark.parametrize(
    ("exp_text", "max_exp", "expected"),
    [
        ("3-5 Yrs", 1.0, False),
        ("2+ Yrs", 1.0, False),
        ("0-2 Yrs", 1.0, True),
        ("1 - 3 Years", 1.0, True),
        ("Fresher", 1.0, True),
        ("Up to 2 Yrs", 1.0, True),
        ("Not Disclosed", 1.0, True),
    ],
)
def test_experience_hard_filter(exp_text: str, max_exp: float, expected: bool) -> None:
    parsed = parse_experience_range(exp_text)
    assert passes_experience_filter(parsed, max_exp) is expected


def test_strong_match_beats_poor_match_using_designation_and_experience_only() -> None:
    cand = _sample_candidate(max_exp=1.0, min_score=40.0)
    resume = _sample_resume()

    # Exact designation + fitting experience even with zero skills/different location passes > 40
    designation_exp_only = JobMatchInput(
        title="Junior Python Developer",
        company="CloudScale India",
        location="Mumbai",
        experience_text="0-2 Yrs",
        skills=[],
        description_snippet="",
    )
    # Unrelated designation even with matching skills/location/experience must fail <= 40
    weak_job = JobMatchInput(
        title="Civil Site Supervisor",
        company="Builders Co",
        location="Bengaluru",
        experience_text="0-2 Yrs",
        skills=["Python", "FastAPI", "SQL", "Docker"],
        description_snippet="Python FastAPI Docker SQL backend work.",
    )
    senior_job = JobMatchInput(
        title="Python Developer",
        company="BigTech",
        location="Bengaluru",
        experience_text="3-5 Yrs",
        skills=["Python", "FastAPI", "SQL"],
        description_snippet="Senior backend architecture.",
    )

    strong_res = score_job_against_candidate(designation_exp_only, resume, cand)
    weak_res = score_job_against_candidate(weak_job, resume, cand)
    senior_res = score_job_against_candidate(senior_job, resume, cand)

    assert strong_res.passed_experience_filter is True
    assert strong_res.passed_threshold is True
    assert strong_res.total_score >= 85.0
    assert strong_res.breakdown["designation_match"] <= 70.0
    assert strong_res.breakdown["experience_fit"] <= 30.0
    assert set(strong_res.breakdown.keys()) == {
        "designation_match",
        "experience_fit",
        "total_score",
    }

    component_sum = (
        strong_res.breakdown["designation_match"]
        + strong_res.breakdown["experience_fit"]
    )
    assert strong_res.total_score == pytest.approx(min(100.0, component_sum), abs=0.05)

    assert weak_res.passed_threshold is False
    assert weak_res.total_score <= 40.0

    assert senior_res.passed_experience_filter is False
    assert senior_res.passed_threshold is False

    tooltip = format_score_breakdown(strong_res.breakdown)
    assert "Designation" in tooltip and "Experience" in tooltip


def test_threshold_strictly_greater_than_min_match_score() -> None:
    resume = _sample_resume()
    job = JobMatchInput(
        title="Software Engineer",
        company="Startup",
        location="Pune",
        experience_text="0-1 Yrs",
        skills=[],
        description_snippet="",
    )
    baseline = score_job_against_candidate(job, resume, _sample_candidate(min_score=0.0))
    exact_score = baseline.total_score
    assert 35.0 <= exact_score < 95.0

    at_threshold = score_job_against_candidate(
        job,
        resume,
        _sample_candidate(min_score=exact_score),
    )
    assert at_threshold.total_score == exact_score
    assert at_threshold.passed_threshold is False

    just_above = score_job_against_candidate(
        job,
        resume,
        _sample_candidate(min_score=max(0.0, exact_score - 0.1)),
    )
    assert just_above.passed_threshold is True


def test_senior_devops_exact_match_scores_100_and_generic_only_roles_fail() -> None:
    cand = CandidateConfig.model_validate(
        {
            "id": "cand_devops",
            "display_name": "DevOps Candidate",
            "enabled": True,
            "resume_dir": "data/candidates/cand_devops/",
            "naukri": {"username": "devops@example.com", "password_env": "DEVOPS_PWD"},
            "preferences": {
                "target_roles": ["Senior DevOps Engineer", "Senior Site Reliability Engineer"],
                "locations": ["Bengaluru"],
                "max_experience_years": 5,
                "min_match_score": 40,
            },
        }
    )
    resume = ParsedResume(
        candidate_id="cand_devops",
        file_path="resume.pdf",
        file_name="resume.pdf",
        file_mtime=1000.0,
        raw_text="Senior DevOps Engineer with 6+ years of experience",
        raw_text_hash="hash_devops",
        skills=["AWS", "Kubernetes"],
        education=["B.Tech"],
        experience_years=6.0,
        titles=["Senior DevOps Engineer"],
    )

    exact_job = JobMatchInput(
        title="Senior Devops Engineer",
        company="Quest Global",
        location="Bengaluru",
        experience_text="3 - 8 years",
    )
    plus_exp_job = JobMatchInput(
        title="Sr DevOps Engineer",
        company="CloudScale",
        location="Bengaluru",
        experience_text="5+ years",
    )
    generic_only_job = JobMatchInput(
        title="SENIOR DATA SCIENTIST - Python",
        company="DataCorp",
        location="Bengaluru",
        experience_text="5 - 8 years",
    )

    exact_res = score_job_against_candidate(exact_job, resume, cand)
    plus_res = score_job_against_candidate(plus_exp_job, resume, cand)
    generic_res = score_job_against_candidate(generic_only_job, resume, cand)

    assert exact_res.breakdown["designation_match"] == 70.0
    assert exact_res.breakdown["experience_fit"] == 30.0
    assert exact_res.total_score == 100.0

    assert plus_res.breakdown["designation_match"] == 70.0
    assert plus_res.breakdown["experience_fit"] == 30.0
    assert plus_res.total_score == 100.0

    assert generic_res.total_score <= 40.0
    assert generic_res.passed_threshold is False

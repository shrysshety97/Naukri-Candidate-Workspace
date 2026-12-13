"""Tests for shared UI job filtering, candidate-switch state clearing, and DataFrame shaping."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from naukri_workspace.db.models import Job
from naukri_workspace.naukri.selectors import build_search_url
from naukri_workspace.ui.filtering import (
    JobFilterCriteria,
    extract_location_options,
    filter_jobs,
    format_posted_time_display,
    jobs_to_dataframe,
    split_jobs_by_apply_type,
    summarize_filter_drop_reasons,
)
from naukri_workspace.ui.state import CANDIDATE_SCOPED_KEYS, clear_candidate_session_state


def _make_job(
    jid: int,
    *,
    title: str = "Python Developer",
    company: str = "Acme",
    location: str = "Bengaluru",
    apply_type: str = "direct",
    score: float = 80.0,
    skills: list[str] | None = None,
    posted_delta_days: int = 1,
    is_approx: bool = True,
) -> Job:
    now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    posted_dt = now - timedelta(days=posted_delta_days)
    return Job(
        id=jid,
        candidate_id="cand_001",
        source_job_id=f"src_{jid}",
        title=title,
        company=company,
        location=location,
        experience_text="0-1 Yrs",
        skills_json=skills or ["Python", "FastAPI"],
        description_snippet="",
        job_url=f"https://naukri.example/{jid}",
        apply_type=apply_type,
        match_score=score,
        score_breakdown_json={"skills_overlap": 32.0, "total_score": score},
        posted_date=posted_dt.strftime("%Y-%m-%d"),
        posted_time_raw=f"{posted_delta_days} days ago" if is_approx else "2026-12-01 12:00",
        posted_time_approx=posted_dt,
        is_posted_time_approx=is_approx,
        scraped_at=now,
    )


def test_filter_jobs_applies_search_role_type_score_time_location_company() -> None:
    ref = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    jobs = [
        _make_job(
            1,
            title="Python Backend Developer",
            company="CloudScale",
            location="Bengaluru",
            apply_type="direct",
            score=85.0,
            skills=["Python", "FastAPI"],
            posted_delta_days=1,
        ),
        _make_job(
            2,
            title="Python Bot Engineer",
            company="FinEdge",
            location="Hyderabad",
            apply_type="bot",
            score=70.0,
            skills=["Python", "Django"],
            posted_delta_days=5,
        ),
        _make_job(
            3,
            title="External Java Dev",
            company="GlobalMart",
            location="Bengaluru",
            apply_type="external",
            score=40.0,  # excluded strictly <= 40
            skills=["Java"],
            posted_delta_days=1,
        ),
    ]

    # Baseline excludes <= 40
    all_kept = filter_jobs(jobs, JobFilterCriteria(), reference_time=ref)
    assert [j.id for j in all_kept] == [1, 2]

    # Search by skill / company
    by_skill = filter_jobs(jobs, JobFilterCriteria(search_text="FastAPI"), reference_time=ref)
    assert [j.id for j in by_skill] == [1]

    # Filter posted within 3d
    recent = filter_jobs(jobs, JobFilterCriteria(posted_within="3d"), reference_time=ref)
    assert [j.id for j in recent] == [1]

    # Filter by apply type + location + company + score
    combined = filter_jobs(
        jobs,
        JobFilterCriteria(
            apply_types=["bot"],
            locations=["Hyderabad"],
            companies=["FinEdge"],
            score_min=65.0,
            score_max=90.0,
        ),
        reference_time=ref,
    )
    assert [j.id for j in combined] == [2]

    buckets = split_jobs_by_apply_type(all_kept)
    assert len(buckets["direct"]) == 1
    assert len(buckets["bot"]) == 1

    df = jobs_to_dataframe(all_kept)
    assert list(df.columns) == [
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
    ]
    assert "approx" in format_posted_time_display(jobs[0]) or "~" in format_posted_time_display(
        jobs[0]
    )


def test_clear_candidate_session_state_removes_all_candidate_keys() -> None:
    fake_state = {key: "stale_value" for key in CANDIDATE_SCOPED_KEYS}
    fake_state["active_candidate_id"] = "cand_001"
    clear_candidate_session_state(fake_state)
    for key in CANDIDATE_SCOPED_KEYS:
        assert key not in fake_state
    assert fake_state["active_candidate_id"] == "cand_001"


def test_compound_locations_flexible_title_and_approx_24h_filtering() -> None:
    ref = datetime(2026, 12, 10, 10, 0, tzinfo=UTC)
    jobs = [
        _make_job(
            10,
            title="Full-Stack Developer/Engineer (Junior)",
            company="Logic Planet",
            location="Bengaluru , Hubballi , Mangaluru",
            apply_type="external",
            score=70.2,
            posted_delta_days=1,
            is_approx=True,
        ),
        _make_job(
            11,
            title="Fullstack Engineer - Intern",
            company="Rapidai",
            location="remote",
            apply_type="external",
            score=44.0,
            posted_delta_days=21,
            is_approx=True,
        ),
    ]
    # Simulate 20 seconds elapsing after scraping ("1 day ago" -> 24h + 20s)
    jobs[0].posted_time_approx = ref - timedelta(hours=24, seconds=20)
    jobs[1].posted_time_approx = ref - timedelta(days=21)

    opts = extract_location_options(jobs)
    assert opts == ["Bengaluru", "Hubballi", "Mangaluru", "Remote"]

    matched = filter_jobs(
        jobs,
        JobFilterCriteria(
            role_keyword="Full Stack",
            locations=["Bengaluru"],
            posted_within="24h",
        ),
        reference_time=ref,
    )
    assert [j.id for j in matched] == [10]

    # When search drops all jobs, diagnostic summary explains why
    empty = filter_jobs(jobs, JobFilterCriteria(search_text="Rust"), reference_time=ref)
    assert empty == []
    reasons = summarize_filter_drop_reasons(
        jobs,
        JobFilterCriteria(search_text="Rust"),
        reference_time=ref,
    )
    assert any("matches 0/2" in r for r in reasons)

    url = build_search_url(
        "https://www.naukri.com",
        "Full Stack Developer",
        "Bengaluru",
        posted_within="24h",
        max_experience_years=1,
    )
    assert "jobAge=1" in url
    assert "sort=f" in url
    assert "experience=1" in url

    remote_url = build_search_url(
        "https://www.naukri.com",
        "Senior DevOps Engineer",
        "Remote",
        posted_within="7d",
        max_experience_years=5,
    )
    assert "-jobs-in-remote" not in remote_url
    assert "/senior-devops-engineer-jobs?" in remote_url
    assert "wfhType=2" in remote_url
    assert "experience=5" in remote_url
    assert "jobAge=7" in remote_url


def test_tokenized_search_role_aliases_and_comma_or_filtering() -> None:
    ref = datetime(2026, 12, 11, 10, 0, tzinfo=UTC)
    jobs = [
        _make_job(
            20,
            title="DevOps Automation Engineer",
            company="Now100",
            skills=["AWS", "Docker", "Kubernetes"],
            score=62.0,
        ),
        _make_job(
            21,
            title="Senior Java & Web Applications Developer",
            company="Net Connect",
            skills=["Java", "SQL"],
            score=52.0,
        ),
        _make_job(
            22,
            title="Application Support Engineer",
            company="Millennium",
            skills=["Linux"],
            score=42.0,
        ),
    ]

    # Multi-word role filter matches non-adjacent words in title
    devops = filter_jobs(
        jobs,
        JobFilterCriteria(role_keyword="DevOps Engineer"),
        reference_time=ref,
    )
    assert [j.id for j in devops] == [20]

    # Abbreviation alias + multi-word match ("Sr Java Dev" -> "Senior Java ... Developer")
    sr_java = filter_jobs(jobs, JobFilterCriteria(role_keyword="Sr Java Dev"), reference_time=ref)
    assert [j.id for j in sr_java] == [21]

    # Comma-separated OR clauses in free-text search across title, company, and skills
    or_res = filter_jobs(jobs, JobFilterCriteria(search_text="Kubernetes, Net Connect"),
                         reference_time=ref)
    assert [j.id for j in or_res] == [20, 21]

    # Multi-word search across title + skills ("Now100 Docker")
    cross_field = filter_jobs(jobs, JobFilterCriteria(search_text="Now100 Docker"),
                              reference_time=ref)
    assert [j.id for j in cross_field] == [20]

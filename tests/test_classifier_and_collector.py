"""Tests for apply-type classification, posted-time parsing, and sequential job collection."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from naukri_workspace.config import CandidateConfig, ensure_candidate_dirs
from naukri_workspace.db import (
    WorkspaceRepository,
    create_db_engine,
    create_session_factory,
    init_db,
)
from naukri_workspace.naukri import (
    CandidateBrowserManager,
    classify_html_fragment,
    collect_matching_jobs_for_candidate,
    parse_posted_time,
)
from naukri_workspace.resume import ParsedResume
from tests.fixtures.mock_naukri_server import MockNaukriServer

FIXTURE_HTML_DIR = Path(__file__).resolve().parent / "fixtures" / "html"


def _candidate() -> CandidateConfig:
    return CandidateConfig.model_validate(
        {
            "id": "cand_001",
            "display_name": "Aarav Sharma",
            "enabled": True,
            "resume_dir": "data/candidates/cand_001/",
            "naukri": {"username": "aarav@example.com", "password_env": "CAND_001_PWD"},
            "preferences": {
                "target_roles": ["Python Developer", "Backend Engineer"],
                "locations": ["Bengaluru"],
                "max_experience_years": 1,
                "min_match_score": 40,
            },
        }
    )


def _resume() -> ParsedResume:
    return ParsedResume(
        candidate_id="cand_001",
        file_path="resume.pdf",
        file_name="resume.pdf",
        file_mtime=100.0,
        raw_text=(
            "Aarav Sharma Python Developer Backend Engineer FastAPI PostgreSQL "
            "Docker SQL Git Pytest"
        ),
        raw_text_hash="h1",
        skills=["Python", "FastAPI", "PostgreSQL", "Docker", "SQL", "Git", "Pytest", "REST API"],
        education=["B.Tech Computer Science"],
        experience_years=1.0,
        titles=["Python Developer", "Backend Engineer"],
    )


def test_classifier_handles_all_four_apply_types_from_fixtures() -> None:
    assert classify_html_fragment((FIXTURE_HTML_DIR / "job_direct.html").read_text()) == "direct"
    assert classify_html_fragment((FIXTURE_HTML_DIR / "job_bot.html").read_text()) == "bot"
    assert (
        classify_html_fragment((FIXTURE_HTML_DIR / "job_external.html").read_text()) == "external"
    )
    assert classify_html_fragment((FIXTURE_HTML_DIR / "job_unknown.html").read_text()) == "unknown"


def test_posted_time_parsing_marks_relative_approximate_and_exact_non_approx() -> None:
    ref = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    rel = parse_posted_time("2 days ago", reference_time=ref)
    assert rel.is_posted_time_approx is True
    assert rel.posted_time_raw == "2 days ago"
    assert rel.posted_date == "2026-12-01"
    assert rel.posted_time_approx == datetime(2026, 12, 1, 12, 0, tzinfo=UTC)

    exact = parse_posted_time("2026-12-01 14:30", reference_time=ref)
    assert exact.is_posted_time_approx is False
    assert exact.posted_date == "2026-12-01"
    assert exact.posted_time_approx == datetime(2026, 12, 1, 14, 30, tzinfo=UTC)


def test_collector_classifies_filters_captures_error_screenshot_and_handles_backoff(
    tmp_path: Path,
) -> None:
    engine = create_db_engine(f"sqlite:///{(tmp_path / 'collect.db').as_posix()}")
    init_db(engine)
    repo = WorkspaceRepository(create_session_factory(engine))
    cand = _candidate()
    paths = ensure_candidate_dirs(cand, tmp_path)
    resume = _resume()

    search_html = """
    <html><body>
      <article class="jobTuple">
        <a class="title" href="/job-listings-101">Junior Python Developer</a>
        <a class="comp-name">CloudScale India</a>
      </article>
      <article class="jobTuple">
        <a class="title" href="/job-listings-102">Backend Engineer</a>
        <a class="comp-name">FinEdge Labs</a>
      </article>
      <article class="jobTuple">
        <a class="title" href="/job-listings-103">Python Backend Engineer</a>
        <a class="comp-name">GlobalMart Tech</a>
      </article>
      <article class="jobTuple">
        <a class="title" href="/job-listings-104">Python API Developer</a>
        <a class="comp-name">MysteryWorks</a>
      </article>
      <article class="jobTuple">
        <a class="title" href="/job-listings-105">Senior Python Architect</a>
        <a class="comp-name">SeniorCorp</a>
      </article>
      <article class="jobTuple">
        <a class="title" href="/job-listings-106">Civil Site Supervisor</a>
        <a class="comp-name">Builders Co</a>
      </article>
      <article class="jobTuple">
        <a class="title" href="/job-listings-999">Broken Job Listing</a>
        <a class="comp-name">FailCorp</a>
      </article>
    </body></html>
    """
    senior_html = """
    <html><body>
      <h1 data-testid="jd-title">Senior Python Architect</h1>
      <div data-testid="jd-company">SeniorCorp</div>
      <div data-testid="jd-experience">4-7 Yrs</div>
      <div data-testid="jd-location">Bengaluru</div>
      <div data-testid="jd-posted">1 day ago</div>
      <div data-testid="jd-skills"><span>Python</span><span>FastAPI</span></div>
      <div data-testid="jd-description">Senior Python leadership.</div>
      <button id="apply-button" data-testid="apply-control">Apply</button>
    </body></html>
    """
    poor_html = """
    <html><body>
      <h1 data-testid="jd-title">Civil Site Supervisor</h1>
      <div data-testid="jd-company">Builders Co</div>
      <div data-testid="jd-experience">0-1 Yrs</div>
      <div data-testid="jd-location">Jaipur</div>
      <div data-testid="jd-posted">3 days ago</div>
      <div data-testid="jd-skills"><span>AutoCAD</span></div>
      <div data-testid="jd-description">Residential site work.</div>
      <button id="apply-button" data-testid="apply-control">Apply</button>
    </body></html>
    """

    manager = CandidateBrowserManager(headless=True, delay_min_sec=0.0, delay_max_sec=0.0)
    try:
        with MockNaukriServer() as server:
            server.state.search_pages["*"] = search_html
            server.state.job_pages = {
                "101": (FIXTURE_HTML_DIR / "job_direct.html").read_text(encoding="utf-8"),
                "102": (FIXTURE_HTML_DIR / "job_bot.html").read_text(encoding="utf-8"),
                "103": (FIXTURE_HTML_DIR / "job_external.html").read_text(encoding="utf-8"),
                "104": (FIXTURE_HTML_DIR / "job_unknown.html").read_text(encoding="utf-8"),
                "105": senior_html,
                "106": poor_html,
            }
            server.state.fail_job_ids.add("999")

            res = collect_matching_jobs_for_candidate(
                manager,
                cand,
                resume,
                paths,
                repo,
                base_url=server.base_url,
                headless=True,
                reference_time=datetime(2026, 12, 3, 12, 0, tzinfo=UTC),
                require_logged_in=False,
            )
            assert res.status == "partial"
            assert res.jobs_evaluated == 6
            assert res.jobs_kept == 4
            assert res.jobs_filtered_out == 2
            assert res.errors_count == 1
            assert len(res.screenshot_paths) == 1
            assert Path(res.screenshot_paths[0]).exists()

            stored = repo.list_jobs("cand_001")
            by_id = {j.source_job_id: j for j in stored}
            assert set(by_id.keys()) == {"101", "102", "103", "104"}
            assert by_id["101"].apply_type == "direct"
            assert by_id["101"].is_posted_time_approx is True
            assert by_id["102"].apply_type == "bot"
            assert by_id["103"].apply_type == "external"
            assert by_id["103"].is_posted_time_approx is False
            assert by_id["104"].apply_type == "unknown"
            assert all(j.match_score > 40.0 for j in stored)
            assert all("designation_match" in j.score_breakdown_json for j in stored)

            # Verify 429 block triggers 3-cycle backoff
            server.state.return_429 = True
            blocked_res = collect_matching_jobs_for_candidate(
                manager,
                cand,
                resume,
                paths,
                repo,
                base_url=server.base_url,
                headless=True,
                backoff_cycles=3,
                require_logged_in=False,
            )
            assert blocked_res.status == "blocked"
            state = repo.get_candidate_state("cand_001")
            assert state is not None and state.backoff_remaining_cycles == 3

            # Next 3 calls consume backoff without touching server
            server.state.return_429 = False
            for expected_rem in (2, 1, 0):
                skip_res = collect_matching_jobs_for_candidate(
                    manager,
                    cand,
                    resume,
                    paths,
                    repo,
                    base_url=server.base_url,
                    headless=True,
                    require_logged_in=False,
                )
                assert skip_res.status == "blocked"
                assert skip_res.pages_visited == 0
                st = repo.get_candidate_state("cand_001")
                assert st is not None and st.backoff_remaining_cycles == expected_rem
    finally:
        manager.shutdown()
        engine.dispose()


def test_collector_enforces_max_50_job_pages_cap(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{(tmp_path / 'cap50.db').as_posix()}")
    init_db(engine)
    repo = WorkspaceRepository(create_session_factory(engine))
    cand = _candidate()
    paths = ensure_candidate_dirs(cand, tmp_path)
    resume = _resume()

    cards = []
    job_pages = {}
    direct_tpl = (FIXTURE_HTML_DIR / "job_direct.html").read_text(encoding="utf-8")
    for idx in range(1, 56):
        jid = f"500{idx:02d}"
        cards.append(
            f'<article class="jobTuple">'
            f'<a class="title" href="/job-listings-{jid}">Python Developer {idx}</a>'
            f'<a class="comp-name">Company {idx}</a>'
            f"</article>"
        )
        job_pages[jid] = direct_tpl

    manager = CandidateBrowserManager(headless=True, delay_min_sec=0.0, delay_max_sec=0.0)
    try:
        with MockNaukriServer() as server:
            server.state.search_pages["*"] = f"<html><body>{''.join(cards)}</body></html>"
            server.state.job_pages = job_pages

            res = collect_matching_jobs_for_candidate(
                manager,
                cand,
                resume,
                paths,
                repo,
                base_url=server.base_url,
                headless=True,
                max_jobs_per_search=50,
                require_logged_in=False,
            )
            assert res.jobs_evaluated == 50
            assert len(repo.list_jobs("cand_001")) == 50
    finally:
        manager.shutdown()
        engine.dispose()


def test_collector_refuses_when_candidate_not_logged_in(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{(tmp_path / 'unauth.db').as_posix()}")
    init_db(engine)
    repo = WorkspaceRepository(create_session_factory(engine))
    cand = _candidate()
    paths = ensure_candidate_dirs(cand, tmp_path)
    resume = _resume()

    manager = CandidateBrowserManager(headless=True, delay_min_sec=0.0, delay_max_sec=0.0)
    try:
        res = collect_matching_jobs_for_candidate(
            manager,
            cand,
            resume,
            paths,
            repo,
            base_url="http://127.0.0.1:9999",
            headless=True,
        )
        assert res.status == "error"
        assert "not logged in" in res.message.casefold()
        assert repo.list_jobs("cand_001") == []
    finally:
        manager.shutdown()
        engine.dispose()


def test_collector_prefilters_senior_search_cards_without_visiting_detail_pages(
    tmp_path: Path,
) -> None:
    engine = create_db_engine(f"sqlite:///{(tmp_path / 'prefilter.db').as_posix()}")
    init_db(engine)
    repo = WorkspaceRepository(create_session_factory(engine))
    cand = _candidate()
    paths = ensure_candidate_dirs(cand, tmp_path)
    resume = _resume()

    search_html = """
    <html><body>
      <div class="srp-jobtuple-wrapper">
        <a class="title" href="/job-listings-101">Junior Python Developer</a>
        <a class="comp-name">CloudScale India</a>
        <span class="expwdth">0-1 Yrs</span>
      </div>
      <div class="srp-jobtuple-wrapper">
        <a class="title" href="/job-listings-901">Senior Architect</a>
        <a class="comp-name">BigCorp</a>
        <span class="expwdth">3-8 Yrs</span>
      </div>
      <div class="srp-jobtuple-wrapper">
        <a class="title" href="/job-listings-902">Lead Engineer</a>
        <a class="comp-name">MegaCorp</a>
        <span class="expwdth">5-10 Yrs</span>
      </div>
    </body></html>
    """

    manager = CandidateBrowserManager(headless=True, delay_min_sec=0.0, delay_max_sec=0.0)
    try:
        with MockNaukriServer() as server:
            server.state.search_pages["*"] = search_html
            server.state.job_pages = {
                "101": (FIXTURE_HTML_DIR / "job_direct.html").read_text(encoding="utf-8"),
                # 901 & 902 deliberately left out (if visited, they would 404 and increment errors)
            }
            res = collect_matching_jobs_for_candidate(
                manager,
                cand,
                resume,
                paths,
                repo,
                base_url=server.base_url,
                headless=True,
                require_logged_in=False,
            )
            assert res.status == "success"
            assert res.errors_count == 0
            # 2 search pages (target_roles) + 1 eligible job detail page (skipped 2 senior cards)
            assert res.pages_visited == 3
            assert res.jobs_filtered_out == 2
            assert res.jobs_kept == 1
    finally:
        manager.shutdown()
        engine.dispose()


def test_browser_navigate_retries_timeout_and_http2_errors() -> None:
    from typing import Any

    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

    calls: list[tuple[str, str]] = []

    class FakeResp:
        status = 200

    class FakePage:
        url = "https://www.naukri.com/test"

        def goto(self, url: str, *, wait_until: str = "load", timeout: int = 30000) -> Any:
            calls.append((url, wait_until))
            if len(calls) == 1:
                raise PlaywrightTimeoutError("Page.goto: Timeout 30000ms exceeded.")
            if len(calls) == 2:
                raise PlaywrightError("Page.goto: net::ERR_HTTP2_PROTOCOL_ERROR")
            return FakeResp()

        def wait_for_load_state(self, state: str, *, timeout: int = 10000) -> None:
            return None

    mgr = CandidateBrowserManager(headless=True, delay_min_sec=0.0, delay_max_sec=0.0)
    try:
        res = mgr.navigate(
            FakePage(),  # type: ignore[arg-type]
            "https://www.naukri.com/search",
            timeout_ms=1000,
            retries=2,
        )
        assert getattr(res, "status", None) == 200
        assert calls == [
            ("https://www.naukri.com/search", "domcontentloaded"),
            ("https://www.naukri.com/search", "commit"),
            ("https://www.naukri.com/search", "commit"),
        ]
    finally:
        mgr.shutdown()


def test_collector_skips_timed_out_search_query_and_keeps_partial_results(
    tmp_path: Path,
) -> None:
    from typing import Any

    from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

    engine = create_db_engine(f"sqlite:///{(tmp_path / 'partial_search.db').as_posix()}")
    init_db(engine)
    repo = WorkspaceRepository(create_session_factory(engine))
    cand = CandidateConfig.model_validate(
        {
            "id": "cand_001",
            "display_name": "Test Candidate",
            "enabled": True,
            "resume_dir": str(tmp_path / "resume"),
            "naukri": {"username": "cand@example.com", "password_env": "CAND_PWD"},
            "preferences": {
                "target_roles": ["Python Developer"],
                "locations": ["Bengaluru", "Remote"],
                "max_experience_years": 2,
                "min_match_score": 40,
            },
        }
    )
    paths = ensure_candidate_dirs(cand, tmp_path)
    resume = _resume()

    class FlakySearchManager(CandidateBrowserManager):
        def navigate(self, page: Any, url: str, **kwargs: Any) -> Any:
            if "wfhType=2" in url:
                raise PlaywrightTimeoutError(f"Page.goto: Timeout 45000ms exceeded on {url}")
            return super().navigate(page, url, **kwargs)

    manager = FlakySearchManager(headless=True, delay_min_sec=0.0, delay_max_sec=0.0)
    try:
        with MockNaukriServer() as server:
            server.state.search_pages["*"] = """
            <html><body>
              <div class="srp-jobtuple-wrapper">
                <a class="title" href="/job-listings-101">Junior Python Developer</a>
                <a class="comp-name">CloudScale India</a>
              </div>
            </body></html>
            """
            server.state.job_pages = {
                "101": (FIXTURE_HTML_DIR / "job_direct.html").read_text(encoding="utf-8"),
            }

            res = collect_matching_jobs_for_candidate(
                manager,
                cand,
                resume,
                paths,
                repo,
                base_url=server.base_url,
                headless=True,
                require_logged_in=False,
            )
            assert res.status == "partial"
            assert res.errors_count == 1
            assert res.jobs_kept == 1
            assert len(res.screenshot_paths) == 1
            assert Path(res.screenshot_paths[0]).exists()
            stored = repo.list_jobs("cand_001")
            assert len(stored) == 1
            assert stored[0].source_job_id == "101"
    finally:
        manager.shutdown()
        engine.dispose()

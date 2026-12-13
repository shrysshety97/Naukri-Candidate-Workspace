"""End-to-end Streamlit AppTest suite for candidate switching, state clearing, UI & export."""

from __future__ import annotations

import json
from pathlib import Path

import docx
import openpyxl
import pytest
from streamlit.testing.v1 import AppTest

from naukri_workspace.ui.state import get_browser_manager, get_repository
from tests.fixtures.mock_naukri_server import MockNaukriServer

FIXTURE_HTML_DIR = Path(__file__).resolve().parent / "fixtures" / "html"


def _write_docx(path: Path, lines: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = docx.Document()
    for line in lines:
        doc.add_paragraph(line)
    doc.save(path)


def _all_rendered_text(at: AppTest) -> str:
    parts: list[str] = []
    for attr in (
        "title",
        "header",
        "subheader",
        "markdown",
        "caption",
        "text",
        "info",
        "warning",
        "error",
        "success",
    ):
        for el in getattr(at, attr, []):
            val = getattr(el, "value", "")
            if val:
                parts.append(str(val))
    for el in getattr(at, "metric", []):
        parts.append(f"{el.label}:{el.value}")
    return "\n".join(parts)


def test_streamlit_candidate_switch_clears_state_filters_and_exports_isolated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_root = Path(__file__).resolve().parents[1]
    app_path = project_root / "app.py"

    # Prepare two enabled candidates (unsorted in JSON to verify display_name sort) + one disabled
    res_dir_a = tmp_path / "data" / "candidates" / "cand_a"
    res_dir_b = tmp_path / "data" / "candidates" / "cand_b"
    _write_docx(
        res_dir_a / "aarav_resume.docx",
        [
            "Aarav Sharma",
            "Python Developer",
            "1 year of experience",
            "Skills: Python, FastAPI, PostgreSQL, Docker, SQL, Git, Pytest",
            "B.Tech Computer Science",
        ],
    )
    _write_docx(
        res_dir_b / "priya_resume.docx",
        [
            "Priya Nair",
            "Data Analyst",
            "1 year of experience",
            "Skills: SQL, Power BI, Excel, Pandas, Python",
            "B.Sc Data Science",
        ],
    )

    secret_a = "AaravTopSecret!789"
    secret_b = "PriyaPlaintextFallback!456"
    cfg_file = tmp_path / "candidates.json"
    cfg_file.write_text(
        json.dumps(
            {
                "candidates": [
                    {
                        "id": "cand_b",
                        "display_name": "Priya Nair",
                        "enabled": True,
                        "resume_dir": str(res_dir_b),
                        "naukri": {
                            "username": "priya@example.com",
                            "password": secret_b,
                        },
                        "preferences": {
                            "target_roles": ["Data Analyst"],
                            "locations": ["Bengaluru"],
                            "max_experience_years": 2,
                            "min_match_score": 40,
                        },
                    },
                    {
                        "id": "cand_c",
                        "display_name": "Disabled Candidate",
                        "enabled": False,
                        "resume_dir": str(tmp_path / "data" / "candidates" / "cand_c"),
                        "naukri": {
                            "username": "disabled@example.com",
                            "password_env": "DISABLED_PWD",
                        },
                        "preferences": {
                            "target_roles": ["QA Engineer"],
                            "locations": ["Pune"],
                            "max_experience_years": 1,
                            "min_match_score": 40,
                        },
                    },
                    {
                        "id": "cand_a",
                        "display_name": "Aarav Sharma",
                        "enabled": True,
                        "resume_dir": str(res_dir_a),
                        "naukri": {
                            "username": "aarav@example.com",
                            "password_env": "CAND_A_PWD",
                        },
                        "preferences": {
                            "target_roles": ["Python Developer", "Backend Engineer"],
                            "locations": ["Bengaluru"],
                            "max_experience_years": 1,
                            "min_match_score": 40,
                        },
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    db_url = f"sqlite:///{(tmp_path / 'ui_test.db').as_posix()}"
    get_browser_manager.clear()
    get_repository.clear()

    with MockNaukriServer() as server:
        server.state.valid_passwords = {
            "aarav@example.com": secret_a,
            "priya@example.com": secret_b,
        }
        server.state.search_pages["Python"] = """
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
        </body></html>
        """
        server.state.search_pages["Data Analyst"] = """
        <html><body>
          <article class="jobTuple">
            <a class="title" href="/job-listings-201">Junior Data Analyst</a>
            <a class="comp-name">InsightHub</a>
          </article>
        </body></html>
        """
        server.state.job_pages = {
            "101": (FIXTURE_HTML_DIR / "job_direct.html").read_text(encoding="utf-8"),
            "102": (FIXTURE_HTML_DIR / "job_bot.html").read_text(encoding="utf-8"),
            "103": (FIXTURE_HTML_DIR / "job_external.html").read_text(encoding="utf-8"),
            "201": """
            <html><body>
              <h1 data-testid="jd-title">Junior Data Analyst</h1>
              <div data-testid="jd-company">InsightHub</div>
              <div data-testid="jd-experience">0-2 Yrs</div>
              <div data-testid="jd-location">Bengaluru</div>
              <div data-testid="jd-posted">1 day ago</div>
              <div data-testid="jd-skills">
                <span>SQL</span><span>Power BI</span><span>Excel</span><span>Python</span>
              </div>
              <div data-testid="jd-description">
                Analyze datasets with SQL, Power BI, Excel, Pandas, and Python.
              </div>
              <button id="apply-button" data-testid="apply-control">Apply</button>
            </body></html>
            """,
        }

        monkeypatch.setenv("PROJECT_ROOT", str(tmp_path))
        monkeypatch.setenv("DATABASE_URL", db_url)
        monkeypatch.setenv("CANDIDATES_CONFIG_PATH", str(cfg_file))
        monkeypatch.setenv("NAUKRI_BASE_URL", server.base_url)
        monkeypatch.setenv("CAND_A_PWD", secret_a)
        monkeypatch.setenv("PLAYWRIGHT_HEADLESS", "true")
        monkeypatch.setenv("SCRAPE_DELAY_MIN_SEC", "0.0")
        monkeypatch.setenv("SCRAPE_DELAY_MAX_SEC", "0.0")
        monkeypatch.setenv("AUTO_LOGIN_ON_SELECT", "true")

        try:
            at = AppTest.from_file(str(app_path), default_timeout=120).run()
            assert not at.exception

            # Candidate dropdown lists enabled candidates sorted alphabetically by display_name
            sb = at.sidebar.selectbox(key="sidebar_candidate_select")
            assert sb.options == ["Aarav Sharma (cand_a)", "Priya Nair (cand_b)"]
            assert at.session_state["active_candidate_id"] == "cand_a"
            assert "aarav_resume.docx" in _all_rendered_text(at)
            assert secret_a not in _all_rendered_text(at)
            assert secret_b not in _all_rendered_text(at)

            # Collect jobs for Candidate A
            at.button(key="btn_find_jobs").click().run()
            assert not at.exception
            assert at.session_state["last_collection_result"].jobs_kept == 3

            # Apply search filter and export Excel for Candidate A
            at.text_input(key="job_search_text").set_value("CloudScale").run()
            at.button(key="btn_export_matched_jobs").click().run()
            assert not at.exception

            bundle = at.session_state["last_export_bundle"]
            assert bundle["count"] == 1
            wb = openpyxl.load_workbook(bundle["xlsx_path"])
            assert wb.sheetnames == ["Direct Apply", "Apply via Bot", "External Site"]
            assert wb["Direct Apply"].max_row == 2
            assert wb["Direct Apply"].cell(2, 1).value == "CloudScale India"
            assert wb["Apply via Bot"].max_row == 1

            # Switch to Candidate B -> clears previous candidate filter state & loads Priya
            at.sidebar.selectbox(key="sidebar_candidate_select").select(
                "Priya Nair (cand_b)"
            ).run()
            assert not at.exception
            assert at.session_state["active_candidate_id"] == "cand_b"
            assert at.text_input(key="job_search_text").value == ""
            assert at.session_state["candidate_creds_warning"] is True
            rendered_b = _all_rendered_text(at)
            assert "priya_resume.docx" in rendered_b
            assert "CloudScale India" not in rendered_b
            assert secret_b not in rendered_b
            assert secret_a not in rendered_b

            # Collect jobs for Candidate B & mark single job as applied
            at.button(key="btn_find_jobs").click().run()
            assert not at.exception
            assert at.session_state["last_collection_result"].jobs_kept == 1
            at.button(key="btn_mark_as_applied").click().run()
            assert not at.exception
            assert "Applied:1" in _all_rendered_text(at)
            assert any("InsightHub" in t.value for t in at.toast)
            repo_check = get_repository(db_url, str(tmp_path))
            apps_b = repo_check.list_applications("cand_b")
            assert len(apps_b) == 1
            assert apps_b[0].company == "InsightHub"
            assert repo_check.list_applications("cand_a") == []
        finally:
            try:
                mgr = get_browser_manager(True, 0.0, 0.0)
                mgr.shutdown()
            finally:
                get_browser_manager.clear()
                get_repository.clear()

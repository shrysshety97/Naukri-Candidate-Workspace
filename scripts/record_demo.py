"""End-to-end live Streamlit demo & Playwright screen recording against local HTML fixtures."""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import docx
import openpyxl
from playwright.sync_api import sync_playwright

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from tests.fixtures.mock_naukri_server import MockNaukriServer  # noqa: E402

FIXTURE_HTML_DIR = PROJECT_ROOT / "tests" / "fixtures" / "html"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _write_docx(path: Path, lines: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = docx.Document()
    for line in lines:
        doc.add_paragraph(line)
    doc.save(path)


def _read_log_safe(log_path: Path) -> str:
    if not log_path.exists():
        return ""
    return log_path.read_text(encoding="utf-8", errors="replace")


def _wait_for_streamlit(
    port: int,
    proc: subprocess.Popen[str],
    log_path: Path,
    timeout_sec: float = 45.0,
) -> None:
    url = f"http://127.0.0.1:{port}/_stcore/health"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        if proc.poll() is not None:
            log_text = _read_log_safe(log_path)
            raise RuntimeError(
                f"Streamlit exited prematurely with code {proc.returncode}\n{log_text}"
            )
        try:
            with opener.open(url, timeout=1.5) as resp:
                if resp.status == 200:
                    return
        except Exception:
            time.sleep(0.4)
    log_text = _read_log_safe(log_path)
    raise TimeoutError(
        f"Streamlit did not become healthy on port {port} within {timeout_sec}s.\n{log_text}"
    )


def _wait_streamlit_idle(page, timeout_ms: int = 25000) -> None:
    # Wait for running indicator to settle if present
    page.wait_for_timeout(600)
    spinner = page.locator('[data-testid="stStatusWidget"]')
    deadline = time.time() + (timeout_ms / 1000.0)
    while time.time() < deadline:
        try:
            text = spinner.inner_text(timeout=300).strip() if spinner.count() > 0 else ""
            if not text or "running" not in text.casefold():
                break
        except Exception:
            break
        page.wait_for_timeout(300)
    page.wait_for_timeout(500)


def run_demo_and_record(output_video_path: Path) -> dict[str, object]:
    """Spin up mock Naukri server + Streamlit and record the 2-candidate workflow."""
    output_video_path.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="naukri_demo_") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        video_dir = tmp_dir / "videos"
        video_dir.mkdir(parents=True, exist_ok=True)

        res_dir_a = tmp_dir / "data" / "candidates" / "cand_001"
        res_dir_b = tmp_dir / "data" / "candidates" / "cand_002"
        _write_docx(
            res_dir_a / "aarav_sharma_resume.docx",
            [
                "Aarav Sharma",
                "Python Developer",
                "1 year of experience",
                "Skills: Python, FastAPI, PostgreSQL, Docker, SQL, Git, Pytest, REST API",
                "B.Tech Computer Science, VTU Bengaluru",
            ],
        )
        _write_docx(
            res_dir_b / "priya_nair_resume.docx",
            [
                "Priya Nair",
                "Data Analyst",
                "1.5 years of experience",
                "Skills: SQL, Power BI, Excel, Pandas, Python, Data Analysis",
                "B.Sc Computer Science, Christ University",
            ],
        )

        cfg_file = tmp_dir / "candidates.json"
        cfg_file.write_text(
            json.dumps(
                {
                    "candidates": [
                        {
                            "id": "cand_001",
                            "display_name": "Aarav Sharma",
                            "enabled": True,
                            "resume_dir": str(res_dir_a),
                            "naukri": {
                                "username": "aarav.sharma@example.com",
                                "password_env": "DEMO_CAND_1_PWD",
                            },
                            "preferences": {
                                "target_roles": ["Python Developer", "Backend Engineer"],
                                "locations": ["Bengaluru"],
                                "max_experience_years": 1,
                                "min_match_score": 40,
                            },
                        },
                        {
                            "id": "cand_002",
                            "display_name": "Priya Nair",
                            "enabled": True,
                            "resume_dir": str(res_dir_b),
                            "naukri": {
                                "username": "priya.nair@example.com",
                                "password_env": "DEMO_CAND_2_PWD",
                            },
                            "preferences": {
                                "target_roles": ["Data Analyst"],
                                "locations": ["Bengaluru"],
                                "max_experience_years": 2,
                                "min_match_score": 40,
                            },
                        },
                    ]
                }
            ),
            encoding="utf-8",
        )

        db_path = tmp_dir / "demo.db"
        db_url = f"sqlite:///{db_path.as_posix()}"
        streamlit_log = tmp_dir / "streamlit.log"

        with MockNaukriServer() as server:
            server.state.valid_passwords = {
                "aarav.sharma@example.com": "DemoSecret!101",
                "priya.nair@example.com": "DemoSecret!202",
            }
            server.state.applied_jobs_html = (
                FIXTURE_HTML_DIR / "applied_jobs.html"
            ).read_text(encoding="utf-8")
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
              <article class="jobTuple">
                <a class="title" href="/job-listings-104">Python API Developer</a>
                <a class="comp-name">MysteryWorks</a>
              </article>
            </body></html>
            """
            server.state.search_pages["Data Analyst"] = """
            <html><body>
              <article class="jobTuple">
                <a class="title" href="/job-listings-201">Junior Data Analyst</a>
                <a class="comp-name">InsightHub</a>
              </article>
              <article class="jobTuple">
                <a class="title" href="/job-listings-202">BI Analyst</a>
                <a class="comp-name">MetricPulse</a>
              </article>
            </body></html>
            """
            server.state.job_pages = {
                "101": (FIXTURE_HTML_DIR / "job_direct.html").read_text(encoding="utf-8"),
                "102": (FIXTURE_HTML_DIR / "job_bot.html").read_text(encoding="utf-8"),
                "103": (FIXTURE_HTML_DIR / "job_external.html").read_text(encoding="utf-8"),
                "104": (FIXTURE_HTML_DIR / "job_unknown.html").read_text(encoding="utf-8"),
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
                    Analyze product metrics using SQL, Power BI, Excel, Pandas, and Python.
                  </div>
                  <button id="apply-button" data-testid="apply-control">Apply</button>
                </body></html>
                """,
                "202": """
                <html><body>
                  <h1 data-testid="jd-title">BI Analyst</h1>
                  <div data-testid="jd-company">MetricPulse</div>
                  <div data-testid="jd-experience">1-2 Yrs</div>
                  <div data-testid="jd-location">Bengaluru</div>
                  <div data-testid="jd-posted">3 hours ago</div>
                  <div data-testid="jd-skills">
                    <span>SQL</span><span>Power BI</span><span>Data Analysis</span>
                  </div>
                  <div data-testid="jd-description">
                    Build Power BI dashboards with SQL and Data Analysis.
                  </div>
                  <a id="apply-button" data-testid="apply-control"
                     href="https://careers.metricpulse.example/apply">
                    Apply on company site
                  </a>
                </body></html>
                """,
            }

            dot_streamlit = tmp_dir / ".streamlit"
            dot_streamlit.mkdir(parents=True, exist_ok=True)
            (dot_streamlit / "credentials.toml").write_text(
                '[general]\nemail = ""\n',
                encoding="utf-8",
            )

            port = _free_port()
            env = os.environ.copy()
            local_app_data = os.environ.get("LOCALAPPDATA", "")
            if local_app_data and "PLAYWRIGHT_BROWSERS_PATH" not in env:
                env["PLAYWRIGHT_BROWSERS_PATH"] = str(Path(local_app_data) / "ms-playwright")
            env.update(
                {
                    "HOME": str(tmp_dir),
                    "USERPROFILE": str(tmp_dir),
                    "PROJECT_ROOT": str(tmp_dir),
                    "DATABASE_URL": db_url,
                    "CANDIDATES_CONFIG_PATH": str(cfg_file),
                    "NAUKRI_BASE_URL": server.base_url,
                    "DEMO_CAND_1_PWD": "DemoSecret!101",
                    "DEMO_CAND_2_PWD": "DemoSecret!202",
                    "PLAYWRIGHT_HEADLESS": "true",
                    "SCRAPE_DELAY_MIN_SEC": "0.0",
                    "SCRAPE_DELAY_MAX_SEC": "0.0",
                    "AUTO_LOGIN_ON_SELECT": "true",
                    "PYTHONPATH": str(PROJECT_ROOT / "src"),
                    "STREAMLIT_BROWSER_GATHER_USAGE_STATS": "false",
                }
            )

            log_fh = streamlit_log.open("w", encoding="utf-8")
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "streamlit",
                    "run",
                    str(PROJECT_ROOT / "app.py"),
                    "--server.headless=true",
                    "--server.address=127.0.0.1",
                    f"--server.port={port}",
                    "--browser.gatherUsageStats=false",
                ],
                cwd=str(PROJECT_ROOT),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                text=True,
            )

            recorded_video: Path | None = None
            export_sheets: list[str] = []
            try:
                _wait_for_streamlit(port, proc, streamlit_log)

                with sync_playwright() as pw:
                    browser = pw.chromium.launch(headless=True)
                    context = browser.new_context(
                        viewport={"width": 1440, "height": 900},
                        record_video_dir=str(video_dir),
                        record_video_size={"width": 1440, "height": 900},
                    )
                    page = context.new_page()
                    page.goto(f"http://127.0.0.1:{port}", wait_until="domcontentloaded")
                    page.get_by_text("Workspace · Aarav Sharma").wait_for(timeout=45000)
                    _wait_streamlit_idle(page)
                    page.wait_for_timeout(1000)

                    # Sync applied jobs for Candidate 1
                    page.get_by_role("button", name="Sync status").click()
                    _wait_streamlit_idle(page)
                    page.wait_for_timeout(800)

                    # Collect matched jobs for Candidate 1
                    page.get_by_role("button", name="Find matching jobs").click()
                    _wait_streamlit_idle(page)
                    page.wait_for_timeout(1000)

                    # Click through all four tabs
                    for tab_prefix in ("Apply via Bot", "External Site", "Unknown", "Direct Apply"):
                        tab = page.get_by_role("tab", name=re.compile(tab_prefix))
                        tab.scroll_into_view_if_needed()
                        tab.click()
                        page.wait_for_timeout(700)

                    # Search and filter
                    search_box = page.get_by_label("Search title, company, or skills")
                    search_box.scroll_into_view_if_needed()
                    search_box.fill("CloudScale")
                    search_box.press("Enter")
                    _wait_streamlit_idle(page)
                    page.wait_for_timeout(900)

                    # Clear search to show full matched workbook export
                    search_box.fill("")
                    search_box.press("Enter")
                    _wait_streamlit_idle(page)
                    page.wait_for_timeout(600)

                    # Export matched jobs Excel workbook
                    export_btn = page.get_by_role("button", name="Export matched jobs")
                    export_btn.scroll_into_view_if_needed()
                    export_btn.click()
                    _wait_streamlit_idle(page)
                    page.wait_for_timeout(900)

                    # Verify generated Excel workbook
                    cand1_exports = sorted(
                        (tmp_dir / "data" / "candidates" / "cand_001" / "exports").glob("*.xlsx")
                    )
                    assert cand1_exports, "Expected .xlsx export for cand_001"
                    wb = openpyxl.load_workbook(cand1_exports[-1])
                    export_sheets = list(wb.sheetnames)

                    # Switch to Candidate 2 via sidebar dropdown -> clears state & auto-logins
                    sidebar_select = page.locator(
                        '[data-testid="stSidebar"] [data-testid="stSelectbox"]'
                    ).first
                    sidebar_select.scroll_into_view_if_needed()
                    sidebar_select.locator("input, [role='combobox']").first.click()
                    page.get_by_role("option", name="Priya Nair (cand_002)").click()
                    _wait_streamlit_idle(page)
                    page.get_by_text("Workspace · Priya Nair").wait_for(timeout=45000)
                    page.wait_for_timeout(900)

                    # Collect & view Candidate 2 jobs
                    page.get_by_role("button", name="Find matching jobs").click()
                    _wait_streamlit_idle(page)
                    page.wait_for_timeout(900)

                    page.get_by_role("tab", name=re.compile("External Site")).click()
                    page.wait_for_timeout(900)

                    video_handle = page.video
                    context.close()
                    if video_handle is not None:
                        recorded_video = Path(video_handle.path())
                    browser.close()
            except Exception:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                log_fh.close()
                print("--- STREAMLIT LOG ON ERROR ---")
                print(_read_log_safe(streamlit_log))
                raise
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                if not log_fh.closed:
                    log_fh.close()

            log_contents = streamlit_log.read_text(encoding="utf-8", errors="replace")
            if recorded_video is not None and recorded_video.exists():
                shutil.copy2(recorded_video, output_video_path)

            video_bytes = output_video_path.stat().st_size if output_video_path.exists() else 0
            return {
                "video_path": str(output_video_path),
                "video_size_bytes": video_bytes,
                "login_requests": list(server.state.login_requests),
                "export_sheets": export_sheets,
                "streamlit_log": log_contents,
            }


if __name__ == "__main__":
    dest = Path(sys.argv[1]) if len(sys.argv) > 1 else PROJECT_ROOT / "demo_recording.webm"
    summary = run_demo_and_record(dest)
    print(json.dumps({k: v for k, v in summary.items() if k != "streamlit_log"}, indent=2))
    print("--- STREAMLIT LOG ---")
    print(summary["streamlit_log"])

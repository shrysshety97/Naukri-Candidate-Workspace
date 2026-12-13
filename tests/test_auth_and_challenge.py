"""Tests for Playwright session reuse, per-candidate isolation, and challenge pause."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from naukri_workspace.config import CandidateConfig, ensure_candidate_dirs, resolve_credentials
from naukri_workspace.db import (
    WorkspaceRepository,
    create_db_engine,
    create_session_factory,
    init_db,
)
from naukri_workspace.logging_utils import SecretRedactionFilter, configure_logging
from naukri_workspace.naukri import (
    CandidateBrowserManager,
    login_candidate,
    resume_after_manual_challenge,
)
from tests.fixtures.mock_naukri_server import MockNaukriServer


def _make_candidate(cid: str, username: str, env_key: str) -> CandidateConfig:
    return CandidateConfig.model_validate(
        {
            "id": cid,
            "display_name": f"Candidate {cid}",
            "enabled": True,
            "resume_dir": f"data/candidates/{cid}/",
            "naukri": {"username": username, "password_env": env_key},
            "preferences": {
                "target_roles": ["Python Developer"],
                "locations": ["Bengaluru"],
                "max_experience_years": 1,
                "min_match_score": 40,
            },
        }
    )


def test_login_reuses_persistent_session_and_isolates_candidates(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    configure_logging()
    engine = create_db_engine(f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    init_db(engine)
    repo = WorkspaceRepository(create_session_factory(engine))

    cand_a = _make_candidate("cand_a", "alice@example.com", "PWD_A")
    cand_b = _make_candidate("cand_b", "bob@example.com", "PWD_B")
    paths_a = ensure_candidate_dirs(cand_a, tmp_path)
    paths_b = ensure_candidate_dirs(cand_b, tmp_path)

    secret_a = "AliceSecret!111"
    secret_b = "BobSecret!222"
    creds_a = resolve_credentials(cand_a, environ={"PWD_A": secret_a})
    creds_b = resolve_credentials(cand_b, environ={"PWD_B": secret_b})

    manager = CandidateBrowserManager(headless=True, delay_min_sec=0.0, delay_max_sec=0.0)
    try:
        with MockNaukriServer() as server:
            server.state.valid_passwords = {
                "alice@example.com": secret_a,
                "bob@example.com": secret_b,
            }

            with caplog.at_level(logging.INFO):
                # First login for Candidate A performs form login
                res1 = login_candidate(
                    manager,
                    cand_a,
                    creds_a,
                    paths_a,
                    repo,
                    base_url=server.base_url,
                    headless=True,
                )
                assert res1.status == "logged_in"
                assert res1.reused_session is False
                assert server.state.login_requests == ["alice@example.com"]

                # Second login for Candidate A reuses persistent profile cookie without form login
                manager.close_candidate_context()
                res2 = login_candidate(
                    manager,
                    cand_a,
                    creds_a,
                    paths_a,
                    repo,
                    base_url=server.base_url,
                    headless=True,
                )
                assert res2.status == "logged_in"
                assert res2.reused_session is True
                assert server.state.login_requests == ["alice@example.com"]

                # Switching to Candidate B uses a completely separate profile and logs in as Bob
                res_b = login_candidate(
                    manager,
                    cand_b,
                    creds_b,
                    paths_b,
                    repo,
                    base_url=server.base_url,
                    headless=True,
                )
                assert res_b.status == "logged_in"
                assert res_b.reused_session is False
                assert server.state.login_requests == ["alice@example.com", "bob@example.com"]

                # Filter caplog with redaction check
                redactor = SecretRedactionFilter()
                for record in caplog.records:
                    redactor.filter(record)
                assert secret_a not in caplog.text
                assert secret_b not in caplog.text
                assert "alice@example.com" not in caplog.text
                assert "bob@example.com" not in caplog.text
    finally:
        manager.shutdown()
        engine.dispose()


def test_challenge_stops_saves_screenshot_and_resumes_after_manual_completion(
    tmp_path: Path,
) -> None:
    engine = create_db_engine(f"sqlite:///{(tmp_path / 'challenge.db').as_posix()}")
    init_db(engine)
    repo = WorkspaceRepository(create_session_factory(engine))

    cand = _make_candidate("cand_ch", "challenge@example.com", "PWD_CH")
    paths = ensure_candidate_dirs(cand, tmp_path)
    creds = resolve_credentials(cand, environ={"PWD_CH": "ChPwd!999"})

    manager = CandidateBrowserManager(headless=True, delay_min_sec=0.0, delay_max_sec=0.0)
    try:
        with MockNaukriServer() as server:
            server.state.valid_passwords = {"challenge@example.com": "ChPwd!999"}
            server.state.require_challenge_for_users.add("challenge@example.com")

            res = login_candidate(
                manager,
                cand,
                creds,
                paths,
                repo,
                base_url=server.base_url,
                headless=True,
            )
            assert res.status == "challenge"
            assert res.screenshot_path is not None
            assert Path(res.screenshot_path).exists()
            state = repo.get_candidate_state("cand_ch")
            assert state is not None and state.login_status == "challenge"

            # Simulate user manually solving the challenge in the opened browser tab
            def _simulate_user_completing_challenge() -> None:
                page = manager.get_active_page_on_worker()
                assert page is not None
                page.fill("input[name='otp_code']", "123456")
                page.click("button[type='submit']")
                page.wait_for_load_state("domcontentloaded")

            manager.run_task(_simulate_user_completing_challenge)

            resumed = resume_after_manual_challenge(
                manager,
                cand,
                creds,
                paths,
                repo,
                base_url=server.base_url,
            )
            assert resumed.status == "logged_in"
            state_after = repo.get_candidate_state("cand_ch")
            assert state_after is not None
            assert state_after.login_status == "logged_in"
            assert state_after.challenge_screenshot_path is None
    finally:
        manager.shutdown()
        engine.dispose()


def test_login_waits_for_delayed_spa_form_and_clicks_login_not_otp_button(
    tmp_path: Path,
) -> None:
    engine = create_db_engine(f"sqlite:///{(tmp_path / 'spa_login.db').as_posix()}")
    init_db(engine)
    repo = WorkspaceRepository(create_session_factory(engine))

    cand = _make_candidate("cand_spa", "spa@example.com", "PWD_SPA")
    paths = ensure_candidate_dirs(cand, tmp_path)
    creds = resolve_credentials(cand, environ={"PWD_SPA": "SpaSecret!123"})

    spa_login_html = """
    <!DOCTYPE html>
    <html><body>
      <div id="root">Loading...</div>
      <script>
        setTimeout(() => {
          document.getElementById("root").innerHTML = `
            <form method="post" action="/nlogin/login">
              <input id="usernameField" type="text" placeholder="Enter Email ID / Username" />
              <input id="passwordField" type="password" placeholder="Enter Password" />
              <button type="submit" class="otpButton">Use OTP to Login</button>
              <button type="submit" class="blue-btn">Login</button>
            </form>
          `;
          // Add name attributes matching Naukri form post on submit
          document.getElementById("usernameField").setAttribute("name", "username");
          document.getElementById("passwordField").setAttribute("name", "password");
        }, 600);
      </script>
    </body></html>
    """

    manager = CandidateBrowserManager(headless=True, delay_min_sec=0.0, delay_max_sec=0.0)
    try:
        with MockNaukriServer() as server:
            server.state.valid_passwords = {"spa@example.com": "SpaSecret!123"}
            server.state.job_pages = {}
            # Override login page via custom route? Easier: test via login_html override!
            server.state.custom_login_html = spa_login_html  # type: ignore[attr-defined]
            res = login_candidate(
                manager,
                cand,
                creds,
                paths,
                repo,
                base_url=server.base_url,
                headless=True,
            )
            assert res.status == "logged_in"
            assert server.state.login_requests == ["spa@example.com"]
    finally:
        manager.shutdown()
        engine.dispose()

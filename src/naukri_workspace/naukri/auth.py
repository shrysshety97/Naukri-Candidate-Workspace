"""Naukri authentication with session reuse and manual CAPTCHA/OTP challenge pause."""

from __future__ import annotations

import contextlib
import logging
import time
from typing import Literal

from playwright.sync_api import Page
from pydantic import BaseModel

from naukri_workspace.config.models import CandidateConfig, CandidatePaths, ResolvedCredentials
from naukri_workspace.db.models import utcnow
from naukri_workspace.db.repository import WorkspaceRepository
from naukri_workspace.naukri import selectors
from naukri_workspace.naukri.browser import (
    CandidateBrowserManager,
    fill_input_reliably,
    first_visible_locator,
    wait_for_first_visible_locator,
)

logger = logging.getLogger(__name__)


class AuthResult(BaseModel):
    """Result of an authentication or manual challenge resume check."""

    candidate_id: str
    status: Literal["logged_in", "session_expired", "challenge", "blocked", "error"]
    reused_session: bool = False
    message: str = ""
    screenshot_path: str | None = None
    current_url: str = ""


def detect_page_guard(page: Page) -> Literal["challenge", "blocked"] | None:
    """Inspect current page for CAPTCHA/OTP challenge or rate-limit block markers.

    Never attempts to bypass, click through, or solve any protection.
    """
    try:
        challenge_combined = ", ".join(selectors.CHALLENGE_SELECTORS)
        loc = page.locator(challenge_combined).first
        if loc.count() > 0 and loc.is_visible():
            return "challenge"
    except Exception:
        pass

    try:
        block_combined = ", ".join(selectors.BLOCK_SELECTORS)
        loc = page.locator(block_combined).first
        if loc.count() > 0 and loc.is_visible():
            return "blocked"
    except Exception:
        pass

    try:
        body_text = page.locator("body").inner_text(timeout=2000).casefold()
    except Exception:
        body_text = ""

    if any(marker in body_text for marker in selectors.CHALLENGE_TEXT_MARKERS):
        return "challenge"
    if any(marker in body_text for marker in selectors.BLOCK_TEXT_MARKERS):
        return "blocked"
    return None


def _has_visible_login_form(page: Page) -> bool:
    return (
        first_visible_locator(page, selectors.LOGIN_USERNAME_SELECTORS) is not None
        or first_visible_locator(page, selectors.LOGIN_PASSWORD_SELECTORS) is not None
    )


def is_unauthenticated_login_page(page: Page) -> bool:
    """Return True if the page is showing or stuck on Naukri's login page."""
    if _has_visible_login_form(page):
        return True
    if first_visible_locator(page, selectors.LOGGED_IN_SELECTORS) is not None:
        return False
    current_url = (page.url or "").casefold()
    return "/nlogin/" in current_url or "nlogin/login" in current_url


def is_logged_in_page(page: Page) -> bool:
    """Return True if an authenticated session indicator is visible without a login form."""
    if _has_visible_login_form(page):
        return False
    return first_visible_locator(page, selectors.LOGGED_IN_SELECTORS) is not None


def _wait_for_homepage_settlement(page: Page, timeout_ms: int = 5000) -> None:
    """Wait briefly for SPA hydration or redirect from /mnjuser/homepage to settle."""
    with contextlib.suppress(Exception):
        page.wait_for_load_state("networkidle", timeout=min(timeout_ms, 3000))
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    while time.monotonic() < deadline:
        if detect_page_guard(page) is not None:
            return
        if is_unauthenticated_login_page(page):
            return
        if is_logged_in_page(page):
            return
        with contextlib.suppress(Exception):
            if page.locator("a[href*='nlogin/login']").count() > 0:
                return
        page.wait_for_timeout(200)


def _wait_for_post_login_outcome(page: Page, timeout_ms: int = 12000) -> None:
    """Wait after clicking Login for redirect, challenge/OTP, or login error."""
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    while time.monotonic() < deadline:
        if detect_page_guard(page) is not None:
            return
        if is_logged_in_page(page):
            return
        if first_visible_locator(page, selectors.LOGIN_ERROR_SELECTORS) is not None:
            return
        page.wait_for_timeout(300)


def _join_url(base_url: str, path: str) -> str:
    return f"{base_url.rstrip('/')}/{path.lstrip('/')}"


def login_candidate(
    browser_manager: CandidateBrowserManager,
    candidate: CandidateConfig,
    creds: ResolvedCredentials,
    paths: CandidatePaths,
    repo: WorkspaceRepository,
    *,
    base_url: str = "https://www.naukri.com",
    headless: bool | None = None,
    backoff_cycles: int = 3,
) -> AuthResult:
    """Authenticate a candidate using their isolated Playwright profile.

    Reuses an existing valid session before navigating to the login form.
    Stops immediately and captures a screenshot if a CAPTCHA/OTP challenge appears.
    """
    remaining_backoff = browser_manager.check_backoff_active(repo, candidate.id)
    if remaining_backoff > 0:
        new_rem = browser_manager.consume_backoff_cycle(repo, candidate.id)
        msg = (
            f"Candidate '{candidate.id}' is in block backoff cooldown "
            f"({remaining_backoff} cycle(s) remaining before this check, {new_rem} left)."
        )
        logger.warning(msg)
        return AuthResult(candidate_id=candidate.id, status="blocked", message=msg)

    run = repo.create_run(candidate.id, "login")

    def _execute() -> AuthResult:
        page = browser_manager.open_candidate_page(
            candidate.id,
            paths.browser_profile_dir,
            headless=headless,
        )

        # 1. Check whether saved browser profile session is already valid
        home_url = _join_url(base_url, selectors.HOME_URL_PATH)
        response = browser_manager.navigate(
            page,
            home_url,
            timeout_ms=45000,
            content_ready_selectors=(
                selectors.LOGGED_IN_SELECTORS + selectors.LOGIN_USERNAME_SELECTORS
            ),
        )
        _wait_for_homepage_settlement(page, timeout_ms=6000)
        if response is not None and response.status == 429:
            shot = browser_manager.capture_screenshot_on_worker(paths.screenshots_dir, "blocked")
            browser_manager.record_block(repo, candidate.id, backoff_cycles=backoff_cycles)
            repo.finish_run(
                candidate.id,
                run.id,
                status="blocked",
                error_message="HTTP 429 rate limit received.",
                screenshot_path=shot,
            )
            return AuthResult(
                candidate_id=candidate.id,
                status="blocked",
                message="Rate limit (HTTP 429) detected. Backing off for 3 cycles.",
                screenshot_path=shot,
                current_url=page.url,
            )

        guard = detect_page_guard(page)
        if guard == "challenge":
            shot = browser_manager.capture_screenshot_on_worker(
                paths.screenshots_dir,
                "challenge",
            )
            repo.upsert_candidate_state(
                candidate.id,
                display_name=candidate.display_name,
                masked_username=creds.masked_username,
                login_status="challenge",
                challenge_screenshot_path=shot,
            )
            repo.finish_run(
                candidate.id,
                run.id,
                status="challenge",
                error_message="CAPTCHA/OTP challenge encountered during session check.",
                screenshot_path=shot,
            )
            return AuthResult(
                candidate_id=candidate.id,
                status="challenge",
                message=(
                    "CAPTCHA or OTP challenge detected. Please complete it manually in the "
                    "opened browser window, then click \"I've completed it\"."
                ),
                screenshot_path=shot,
                current_url=page.url,
            )
        if guard == "blocked":
            shot = browser_manager.capture_screenshot_on_worker(paths.screenshots_dir, "blocked")
            browser_manager.record_block(repo, candidate.id, backoff_cycles=backoff_cycles)
            repo.finish_run(
                candidate.id,
                run.id,
                status="blocked",
                error_message="Access block detected on homepage.",
                screenshot_path=shot,
            )
            return AuthResult(
                candidate_id=candidate.id,
                status="blocked",
                message="Access block detected. Backing off for 3 cycles.",
                screenshot_path=shot,
                current_url=page.url,
            )

        if is_logged_in_page(page):
            browser_manager.reset_block_state(repo, candidate.id)
            repo.upsert_candidate_state(
                candidate.id,
                display_name=candidate.display_name,
                masked_username=creds.masked_username,
                login_status="logged_in",
                clear_challenge_screenshot=True,
                last_login_at=utcnow(),
            )
            repo.finish_run(candidate.id, run.id, status="success", items_processed=1)
            logger.info(
                "Reused saved Naukri session for '%s' (%s)",
                candidate.id,
                creds.masked_username,
            )
            return AuthResult(
                candidate_id=candidate.id,
                status="logged_in",
                reused_session=True,
                message="Reused existing saved Naukri session.",
                current_url=page.url,
            )

        # 2. Saved session expired or absent -> perform login sequentially
        login_url = _join_url(base_url, selectors.LOGIN_URL_PATH)
        if not is_unauthenticated_login_page(page):
            browser_manager.sleep_between_requests()
            login_resp = browser_manager.navigate(
                page,
                login_url,
                timeout_ms=45000,
                content_ready_selectors=selectors.LOGIN_USERNAME_SELECTORS,
            )
            if login_resp is not None and login_resp.status == 429:
                shot = browser_manager.capture_screenshot_on_worker(
                    paths.screenshots_dir,
                    "blocked",
                )
                browser_manager.record_block(repo, candidate.id, backoff_cycles=backoff_cycles)
                repo.finish_run(
                    candidate.id,
                    run.id,
                    status="blocked",
                    error_message="HTTP 429 on login page.",
                    screenshot_path=shot,
                )
                return AuthResult(
                    candidate_id=candidate.id,
                    status="blocked",
                    message="Rate limit (HTTP 429) on login page. Backing off for 3 cycles.",
                    screenshot_path=shot,
                    current_url=page.url,
                )

        # Wait for Naukri's React SPA login form to mount before inspecting fields
        user_input = wait_for_first_visible_locator(
            page,
            selectors.LOGIN_USERNAME_SELECTORS,
            timeout_ms=12000,
        )
        guard = detect_page_guard(page)
        if guard == "challenge":
            shot = browser_manager.capture_screenshot_on_worker(
                paths.screenshots_dir,
                "challenge",
            )
            repo.upsert_candidate_state(
                candidate.id,
                display_name=candidate.display_name,
                masked_username=creds.masked_username,
                login_status="challenge",
                challenge_screenshot_path=shot,
            )
            repo.finish_run(
                candidate.id,
                run.id,
                status="challenge",
                error_message="CAPTCHA/OTP challenge on login page.",
                screenshot_path=shot,
            )
            return AuthResult(
                candidate_id=candidate.id,
                status="challenge",
                message=(
                    "CAPTCHA or OTP challenge detected on login page. Please complete it "
                    "manually in the opened browser window, then click \"I've completed it\"."
                ),
                screenshot_path=shot,
                current_url=page.url,
            )
        if guard == "blocked":
            shot = browser_manager.capture_screenshot_on_worker(paths.screenshots_dir, "blocked")
            browser_manager.record_block(repo, candidate.id, backoff_cycles=backoff_cycles)
            repo.finish_run(
                candidate.id,
                run.id,
                status="blocked",
                error_message="Blocked on login page.",
                screenshot_path=shot,
            )
            return AuthResult(
                candidate_id=candidate.id,
                status="blocked",
                message="Access block detected on login page. Backing off for 3 cycles.",
                screenshot_path=shot,
                current_url=page.url,
            )

        pass_input = wait_for_first_visible_locator(
            page,
            selectors.LOGIN_PASSWORD_SELECTORS,
            timeout_ms=4000,
        )
        submit_btn = wait_for_first_visible_locator(
            page,
            selectors.LOGIN_SUBMIT_SELECTORS,
            timeout_ms=4000,
        )

        if user_input is None or pass_input is None or submit_btn is None:
            shot = browser_manager.capture_screenshot_on_worker(
                paths.screenshots_dir,
                "login_missing_fields",
            )
            repo.upsert_candidate_state(
                candidate.id,
                display_name=candidate.display_name,
                masked_username=creds.masked_username,
                login_status="session_expired",
            )
            repo.finish_run(
                candidate.id,
                run.id,
                status="error",
                error_message="Login form fields not found on Naukri login page.",
                screenshot_path=shot,
            )
            return AuthResult(
                candidate_id=candidate.id,
                status="error",
                message="Could not locate Naukri login form fields.",
                screenshot_path=shot,
                current_url=page.url,
            )

        fill_input_reliably(user_input, creds.username)
        # Never log password; read strictly from SecretStr at fill time
        fill_input_reliably(pass_input, creds.password.get_secret_value())
        submit_btn.click()
        with contextlib.suppress(Exception):
            page.wait_for_load_state("domcontentloaded", timeout=10000)
        _wait_for_post_login_outcome(page, timeout_ms=12000)

        guard_after = detect_page_guard(page)
        if guard_after == "challenge":
            shot = browser_manager.capture_screenshot_on_worker(
                paths.screenshots_dir,
                "challenge",
            )
            repo.upsert_candidate_state(
                candidate.id,
                display_name=candidate.display_name,
                masked_username=creds.masked_username,
                login_status="challenge",
                challenge_screenshot_path=shot,
            )
            repo.finish_run(
                candidate.id,
                run.id,
                status="challenge",
                error_message="CAPTCHA/OTP challenge after submitting login.",
                screenshot_path=shot,
            )
            return AuthResult(
                candidate_id=candidate.id,
                status="challenge",
                message=(
                    "CAPTCHA or OTP verification required. Complete it manually in the "
                    "opened browser window, then click \"I've completed it\"."
                ),
                screenshot_path=shot,
                current_url=page.url,
            )
        if guard_after == "blocked":
            shot = browser_manager.capture_screenshot_on_worker(paths.screenshots_dir, "blocked")
            browser_manager.record_block(repo, candidate.id, backoff_cycles=backoff_cycles)
            repo.finish_run(
                candidate.id,
                run.id,
                status="blocked",
                error_message="Blocked after login attempt.",
                screenshot_path=shot,
            )
            return AuthResult(
                candidate_id=candidate.id,
                status="blocked",
                message="Access blocked after login attempt. Backing off for 3 cycles.",
                screenshot_path=shot,
                current_url=page.url,
            )

        if is_logged_in_page(page):
            browser_manager.reset_block_state(repo, candidate.id)
            repo.upsert_candidate_state(
                candidate.id,
                display_name=candidate.display_name,
                masked_username=creds.masked_username,
                login_status="logged_in",
                clear_challenge_screenshot=True,
                last_login_at=utcnow(),
            )
            repo.finish_run(candidate.id, run.id, status="success", items_processed=1)
            logger.info("Logged in to Naukri for '%s' (%s)", candidate.id, creds.masked_username)
            return AuthResult(
                candidate_id=candidate.id,
                status="logged_in",
                reused_session=False,
                message="Logged in to Naukri successfully.",
                current_url=page.url,
            )

        err_loc = first_visible_locator(page, selectors.LOGIN_ERROR_SELECTORS)
        err_text = err_loc.inner_text().strip() if err_loc is not None else "Login did not succeed."
        shot = browser_manager.capture_screenshot_on_worker(paths.screenshots_dir, "login_failed")
        repo.upsert_candidate_state(
            candidate.id,
            display_name=candidate.display_name,
            masked_username=creds.masked_username,
            login_status="session_expired",
        )
        repo.finish_run(
            candidate.id,
            run.id,
            status="error",
            error_message=err_text,
            screenshot_path=shot,
        )
        return AuthResult(
            candidate_id=candidate.id,
            status="session_expired",
            message=err_text,
            screenshot_path=shot,
            current_url=page.url,
        )

    try:
        return browser_manager.run_task(_execute)
    except Exception as exc:
        logger.exception("Unexpected authentication error for '%s': %s", candidate.id, exc)
        repo.upsert_candidate_state(
            candidate.id,
            display_name=candidate.display_name,
            masked_username=creds.masked_username,
            login_status="error",
        )
        repo.finish_run(candidate.id, run.id, status="error", error_message=str(exc))
        return AuthResult(
            candidate_id=candidate.id,
            status="error",
            message=f"Authentication error: {exc}",
        )


def resume_after_manual_challenge(
    browser_manager: CandidateBrowserManager,
    candidate: CandidateConfig,
    creds: ResolvedCredentials,
    paths: CandidatePaths,
    repo: WorkspaceRepository,
    *,
    base_url: str = "https://www.naukri.com",
) -> AuthResult:
    """Verify session status after the user manually solved CAPTCHA/OTP in the open browser."""

    def _check_resumed() -> AuthResult:
        page = browser_manager.get_active_page_on_worker()
        if page is None:
            page = browser_manager.open_candidate_page(
                candidate.id,
                paths.browser_profile_dir,
            )
            browser_manager.navigate(
                page,
                _join_url(base_url, selectors.HOME_URL_PATH),
                timeout_ms=45000,
                content_ready_selectors=selectors.LOGGED_IN_SELECTORS,
            )

        guard = detect_page_guard(page)
        if guard == "challenge":
            shot = browser_manager.capture_screenshot_on_worker(
                paths.screenshots_dir,
                "challenge_still_present",
            )
            repo.upsert_candidate_state(
                candidate.id,
                login_status="challenge",
                challenge_screenshot_path=shot,
            )
            return AuthResult(
                candidate_id=candidate.id,
                status="challenge",
                message="Challenge page is still active. Please finish verification first.",
                screenshot_path=shot,
                current_url=page.url,
            )

        if is_logged_in_page(page):
            browser_manager.reset_block_state(repo, candidate.id)
            repo.upsert_candidate_state(
                candidate.id,
                display_name=candidate.display_name,
                masked_username=creds.masked_username,
                login_status="logged_in",
                clear_challenge_screenshot=True,
                last_login_at=utcnow(),
            )
            return AuthResult(
                candidate_id=candidate.id,
                status="logged_in",
                reused_session=True,
                message="Manual verification confirmed. Logged in.",
                current_url=page.url,
            )

        # Fallback: navigate once to homepage in the same persistent context
        browser_manager.navigate(
            page,
            _join_url(base_url, selectors.HOME_URL_PATH),
            timeout_ms=45000,
            content_ready_selectors=selectors.LOGGED_IN_SELECTORS,
        )
        if is_logged_in_page(page):
            browser_manager.reset_block_state(repo, candidate.id)
            repo.upsert_candidate_state(
                candidate.id,
                display_name=candidate.display_name,
                masked_username=creds.masked_username,
                login_status="logged_in",
                clear_challenge_screenshot=True,
                last_login_at=utcnow(),
            )
            return AuthResult(
                candidate_id=candidate.id,
                status="logged_in",
                reused_session=True,
                message="Manual verification confirmed. Logged in.",
                current_url=page.url,
            )

        shot = browser_manager.capture_screenshot_on_worker(
            paths.screenshots_dir,
            "challenge_not_logged_in",
        )
        repo.upsert_candidate_state(
            candidate.id,
            login_status="session_expired",
        )
        return AuthResult(
            candidate_id=candidate.id,
            status="session_expired",
            message="Still not logged in after verification.",
            screenshot_path=shot,
            current_url=page.url,
        )

    return browser_manager.run_task(_check_resumed)

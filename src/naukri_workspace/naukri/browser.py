"""Single-worker Playwright manager with per-candidate persistent context isolation."""

from __future__ import annotations

import contextlib
import logging
import random
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, TypeVar

from playwright.sync_api import (
    BrowserContext,
    Page,
    Playwright,
    Response,
    sync_playwright,
)
from playwright.sync_api import (
    Error as PlaywrightError,
)
from playwright.sync_api import (
    TimeoutError as PlaywrightTimeoutError,
)

from naukri_workspace.db.repository import WorkspaceRepository

logger = logging.getLogger(__name__)
T = TypeVar("T")

_RETRYABLE_NAV_MARKERS: tuple[str, ...] = (
    "err_http2_protocol_error",
    "err_connection_closed",
    "err_connection_reset",
    "err_timed_out",
    "err_network_changed",
    "ns_error_net_",
)


def _has_any_css_match(page: Page, selectors: tuple[str, ...]) -> bool:
    css_only = [s for s in selectors if s and ":has-text(" not in s]
    if not css_only:
        return False
    with contextlib.suppress(Exception):
        return page.locator(", ".join(css_only)).first.count() > 0
    return False


class CandidateBrowserManager:
    """Manages one isolated Chromium persistent context at a time on a dedicated worker thread.

    Running Playwright's sync API inside a single-thread executor prevents greenlet
    cross-thread errors across Streamlit reruns and guarantees two candidates never
    execute browser automation in parallel.
    """

    def __init__(
        self,
        *,
        headless: bool = False,
        delay_min_sec: float = 3.0,
        delay_max_sec: float = 8.0,
    ) -> None:
        self._headless = headless
        self._delay_min_sec = delay_min_sec
        self._delay_max_sec = delay_max_sec
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="naukri-pw")
        self._lock = threading.RLock()

        # Owned exclusively by the single Playwright worker thread
        self._playwright: Playwright | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None
        self._active_candidate_id: str | None = None
        self._active_profile_dir: Path | None = None

    @property
    def active_candidate_id(self) -> str | None:
        return self._active_candidate_id

    def run_task(self, fn: Callable[[], T]) -> T:
        """Execute a Playwright operation sequentially on the single worker thread."""
        with self._lock:
            future = self._executor.submit(fn)
            return future.result()

    def sleep_between_requests(self) -> float:
        """Sleep a randomized 3-8s (or configured) interval between sequential navigations."""
        if self._delay_max_sec <= 0:
            return 0.0
        delay = random.uniform(self._delay_min_sec, self._delay_max_sec)
        time.sleep(delay)
        return delay

    def navigate(
        self,
        page: Page,
        url: str,
        *,
        timeout_ms: int = 35000,
        wait_until: Literal["commit", "domcontentloaded", "load", "networkidle"] = (
            "domcontentloaded"
        ),
        retries: int = 1,
        content_ready_selectors: tuple[str, ...] = (),
    ) -> Response | None:
        """Navigate sequentially with one fallback retry on timeout or transient CDN drop."""
        last_exc: Exception | None = None
        total_attempts = 1 + max(0, retries)
        for attempt in range(total_attempts):
            attempt_wait = wait_until if attempt == 0 else "commit"
            try:
                resp = page.goto(url, wait_until=attempt_wait, timeout=timeout_ms)
                status = getattr(resp, "status", 200) if resp is not None else 200
                if attempt > 0 and status < 400:
                    with contextlib.suppress(Exception):
                        page.wait_for_load_state("domcontentloaded", timeout=min(10000, timeout_ms))
                return resp
            except PlaywrightTimeoutError as exc:
                last_exc = exc
                if content_ready_selectors and _has_any_css_match(page, content_ready_selectors):
                    logger.info(
                        "Navigation timed out waiting for domcontentloaded on '%s', "
                        "but expected DOM elements already rendered; continuing.",
                        url,
                    )
                    return None
                logger.warning(
                    "Navigation timeout (%dms, wait_until=%s) on attempt %d/%d for '%s'",
                    timeout_ms,
                    attempt_wait,
                    attempt + 1,
                    total_attempts,
                    url,
                )
            except PlaywrightError as exc:
                last_exc = exc
                msg_lower = str(exc).casefold()
                if not any(marker in msg_lower for marker in _RETRYABLE_NAV_MARKERS):
                    raise
                logger.warning(
                    "Transient network error on attempt %d/%d for '%s': %s",
                    attempt + 1,
                    total_attempts,
                    url,
                    exc,
                )

            if attempt + 1 < total_attempts and self._delay_max_sec > 0:
                time.sleep(max(1.5, self._delay_min_sec))

        assert last_exc is not None
        raise last_exc

    def open_candidate_page(
        self,
        candidate_id: str,
        profile_dir: Path,
        *,
        headless: bool | None = None,
    ) -> Page:
        """Ensure an isolated persistent context is open for ``candidate_id`` on the worker thread.

        Must be called inside ``run_task(...)``.
        """
        resolved_profile = Path(profile_dir).resolve()
        resolved_profile.mkdir(parents=True, exist_ok=True)
        use_headless = self._headless if headless is None else headless

        if (
            self._context is not None
            and self._active_candidate_id == candidate_id
            and self._active_profile_dir == resolved_profile
            and self._page is not None
            and not self._page.is_closed()
        ):
            try:
                _ = self._page.url
                return self._page
            except Exception:
                pass

        self._close_context_on_worker()

        if self._playwright is None:
            self._playwright = sync_playwright().start()

        logger.info(
            "Launching isolated Playwright browser profile for candidate '%s' (headless=%s)",
            candidate_id,
            use_headless,
        )
        self._context = self._playwright.chromium.launch_persistent_context(
            user_data_dir=str(resolved_profile),
            headless=use_headless,
            viewport={"width": 1366, "height": 840},
        )
        pages = self._context.pages
        self._page = pages[0] if pages else self._context.new_page()
        self._active_candidate_id = candidate_id
        self._active_profile_dir = resolved_profile
        return self._page

    def get_active_page_on_worker(self) -> Page | None:
        if self._page is not None and not self._page.is_closed():
            return self._page
        return None

    def capture_screenshot_on_worker(self, screenshots_dir: Path, prefix: str) -> str | None:
        """Capture PNG screenshot of active page into candidate's screenshots_dir."""
        page = self.get_active_page_on_worker()
        if page is None:
            return None
        screenshots_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S_%f")
        out_path = (screenshots_dir / f"{prefix}_{stamp}.png").resolve()
        try:
            page.screenshot(path=str(out_path), full_page=True)
            return str(out_path)
        except Exception as exc:
            logger.warning("Failed to capture screenshot (%s): %s", prefix, exc)
            return None

    def close_candidate_context(self) -> None:
        """Close the currently open candidate browser context (safe from any caller thread)."""
        self.run_task(self._close_context_on_worker)

    def _close_context_on_worker(self) -> None:
        if self._context is not None:
            prev_id = self._active_candidate_id
            try:
                self._context.close()
            except Exception as exc:
                logger.warning("Error closing context for '%s': %s", prev_id, exc)
            finally:
                self._context = None
                self._page = None
                self._active_candidate_id = None
                self._active_profile_dir = None

    def shutdown(self) -> None:
        """Close browser context, stop Playwright, and shut down the worker thread."""
        def _stop() -> None:
            self._close_context_on_worker()
            if self._playwright is not None:
                try:
                    self._playwright.stop()
                finally:
                    self._playwright = None

        try:
            self.run_task(_stop)
        finally:
            self._executor.shutdown(wait=True)

    @staticmethod
    def check_backoff_active(repo: WorkspaceRepository, candidate_id: str) -> int:
        """Return remaining backoff cycles if candidate is currently cooling down."""
        state = repo.get_candidate_state(candidate_id)
        if state is None:
            return 0
        return max(0, int(state.backoff_remaining_cycles))

    @staticmethod
    def consume_backoff_cycle(repo: WorkspaceRepository, candidate_id: str) -> int:
        """Decrement one backoff cycle when skipping an action during cooldown."""
        state = repo.get_candidate_state(candidate_id)
        if state is None or state.backoff_remaining_cycles <= 0:
            return 0
        remaining = max(0, state.backoff_remaining_cycles - 1)
        repo.upsert_candidate_state(
            candidate_id,
            backoff_remaining_cycles=remaining,
        )
        return remaining

    @staticmethod
    def record_block(
        repo: WorkspaceRepository,
        candidate_id: str,
        *,
        backoff_cycles: int = 3,
    ) -> int:
        """Record a block/rate-limit event and enforce ``backoff_cycles`` cooldown."""
        state = repo.get_candidate_state(candidate_id)
        blocks = (state.consecutive_blocks if state else 0) + 1
        repo.upsert_candidate_state(
            candidate_id,
            login_status="blocked",
            consecutive_blocks=blocks,
            backoff_remaining_cycles=backoff_cycles,
        )
        return backoff_cycles

    @staticmethod
    def reset_block_state(repo: WorkspaceRepository, candidate_id: str) -> None:
        repo.upsert_candidate_state(
            candidate_id,
            consecutive_blocks=0,
            backoff_remaining_cycles=0,
        )


def first_visible_locator(page: Any, selectors: tuple[str, ...]) -> Any | None:
    """Return first visible Playwright locator matching ``selectors``, or None."""
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            if loc.count() > 0 and loc.is_visible():
                return loc
        except Exception:
            continue
    return None


def wait_for_first_visible_locator(
    page: Any,
    selectors: tuple[str, ...],
    *,
    timeout_ms: int = 12000,
    poll_interval_ms: int = 250,
) -> Any | None:
    """Poll until any selector in ``selectors`` becomes visible, or return None."""
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    while True:
        found = first_visible_locator(page, selectors)
        if found is not None:
            return found
        if time.monotonic() >= deadline:
            return None
        try:
            page.wait_for_timeout(poll_interval_ms)
        except Exception:
            time.sleep(poll_interval_ms / 1000.0)


def fill_input_reliably(locator: Any, value: str) -> None:
    """Focus, clear, and fill an input so React/controlled forms register the value."""
    locator.click()
    locator.fill("")
    locator.fill(value)
    try:
        current = locator.input_value(timeout=1000)
    except Exception:
        current = value
    if current != value:
        locator.click()
        locator.press("Control+A")
        locator.press_sequentially(value, delay=20)

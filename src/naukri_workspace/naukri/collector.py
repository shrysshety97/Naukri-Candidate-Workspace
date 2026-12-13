"""Sequential job collector, posted-time parser, and per-candidate scorer/persister."""

from __future__ import annotations

import contextlib
import hashlib
import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Literal
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
from playwright.sync_api import Page
from pydantic import BaseModel, Field

from naukri_workspace.config.models import CandidateConfig, CandidatePaths
from naukri_workspace.db.repository import WorkspaceRepository
from naukri_workspace.matching import (
    JobMatchInput,
    parse_experience_range,
    passes_experience_filter,
    score_job_against_candidate,
)
from naukri_workspace.naukri import selectors
from naukri_workspace.naukri.auth import detect_page_guard, is_unauthenticated_login_page
from naukri_workspace.naukri.browser import CandidateBrowserManager
from naukri_workspace.naukri.classifier import classify_html_fragment, classify_job_page
from naukri_workspace.resume.models import ParsedResume

logger = logging.getLogger(__name__)

_REL_HOURS_RE = re.compile(r"(?i)(\d+)\s*(?:\+\s*)?(?:hours?|hrs?)\s*ago")
_REL_MINS_RE = re.compile(r"(?i)(\d+)\s*(?:\+\s*)?(?:minutes?|mins?)\s*ago")
_REL_DAYS_RE = re.compile(r"(?i)(\d+)\s*(?:\+\s*)?(?:days?|d)\s*ago")
_REL_WEEKS_RE = re.compile(r"(?i)(\d+)\s*(?:\+\s*)?(?:weeks?|wks?)\s*ago")
_JOB_ID_DIGITS_RE = re.compile(r"-(\d{5,})(?:[/?#]|$)")


class PostedTimeInfo(BaseModel):
    """Normalized posted date and time representation."""

    posted_date: str
    posted_time_raw: str
    posted_time_approx: datetime | None = None
    is_posted_time_approx: bool = False


class CollectionResult(BaseModel):
    """Summary of a sequential job collection and scoring run for one candidate."""

    candidate_id: str
    run_id: int
    status: Literal["success", "challenge", "blocked", "partial", "error"]
    pages_visited: int = 0
    jobs_evaluated: int = 0
    jobs_kept: int = 0
    jobs_filtered_out: int = 0
    errors_count: int = 0
    message: str = ""
    screenshot_paths: list[str] = Field(default_factory=list)


def parse_posted_time(
    raw_text: str | None,
    *,
    reference_time: datetime | None = None,
) -> PostedTimeInfo:
    """Parse Naukri posted date/time text; compute approximate timestamp when relative."""
    now = reference_time or datetime.now(UTC)
    raw = re.sub(r"\s+", " ", (raw_text or "").strip())
    if not raw:
        return PostedTimeInfo(
            posted_date=now.strftime("%Y-%m-%d"),
            posted_time_raw="",
            posted_time_approx=now,
            is_posted_time_approx=True,
        )

    lowered = raw.casefold()
    if "just now" in lowered or "few hours" in lowered or "today" in lowered:
        approx = now - timedelta(hours=2) if "few hours" in lowered else now
        return PostedTimeInfo(
            posted_date=approx.strftime("%Y-%m-%d"),
            posted_time_raw=raw,
            posted_time_approx=approx,
            is_posted_time_approx=True,
        )

    if "yesterday" in lowered:
        approx = now - timedelta(days=1)
        return PostedTimeInfo(
            posted_date=approx.strftime("%Y-%m-%d"),
            posted_time_raw=raw,
            posted_time_approx=approx,
            is_posted_time_approx=True,
        )

    if m := _REL_MINS_RE.search(raw):
        approx = now - timedelta(minutes=int(m.group(1)))
        return PostedTimeInfo(
            posted_date=approx.strftime("%Y-%m-%d"),
            posted_time_raw=raw,
            posted_time_approx=approx,
            is_posted_time_approx=True,
        )

    if m := _REL_HOURS_RE.search(raw):
        approx = now - timedelta(hours=int(m.group(1)))
        return PostedTimeInfo(
            posted_date=approx.strftime("%Y-%m-%d"),
            posted_time_raw=raw,
            posted_time_approx=approx,
            is_posted_time_approx=True,
        )

    if m := _REL_DAYS_RE.search(raw):
        approx = now - timedelta(days=int(m.group(1)))
        return PostedTimeInfo(
            posted_date=approx.strftime("%Y-%m-%d"),
            posted_time_raw=raw,
            posted_time_approx=approx,
            is_posted_time_approx=True,
        )

    if m := _REL_WEEKS_RE.search(raw):
        approx = now - timedelta(weeks=int(m.group(1)))
        return PostedTimeInfo(
            posted_date=approx.strftime("%Y-%m-%d"),
            posted_time_raw=raw,
            posted_time_approx=approx,
            is_posted_time_approx=True,
        )

    # Try explicit date/time formats
    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%d %b %Y, %I:%M %p",
        "%d %b %Y %H:%M",
    ):
        try:
            dt = datetime.strptime(raw, fmt).replace(tzinfo=UTC)
            return PostedTimeInfo(
                posted_date=dt.strftime("%Y-%m-%d"),
                posted_time_raw=raw,
                posted_time_approx=dt,
                is_posted_time_approx=False,
            )
        except ValueError:
            continue

    for date_fmt in ("%Y-%m-%d", "%d %b %Y", "%d-%m-%Y"):
        try:
            dt = datetime.strptime(raw, date_fmt).replace(tzinfo=UTC)
            return PostedTimeInfo(
                posted_date=dt.strftime("%Y-%m-%d"),
                posted_time_raw=raw,
                posted_time_approx=dt,
                is_posted_time_approx=True,
            )
        except ValueError:
            continue

    return PostedTimeInfo(
        posted_date=now.strftime("%Y-%m-%d"),
        posted_time_raw=raw,
        posted_time_approx=now,
        is_posted_time_approx=True,
    )


def extract_source_job_id(url: str) -> str:
    """Derive a stable source_job_id from a Naukri job URL."""
    parsed = urlparse(url)
    path = parsed.path.rstrip("/")
    if match := _JOB_ID_DIGITS_RE.search(path):
        return match.group(1)
    if path.startswith("/job-listings-"):
        slug = path.removeprefix("/job-listings-").strip("/")
        if slug:
            return slug[:120]
    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]
    return f"job_{digest}"


def _soup_first_text(soup: BeautifulSoup, css_selectors: tuple[str, ...]) -> str:
    for sel in css_selectors:
        el = soup.select_one(sel)
        if el is not None:
            text = el.get_text(" ", strip=True)
            if text:
                return text
    return ""


def _soup_all_texts(soup: BeautifulSoup, css_selectors: tuple[str, ...]) -> list[str]:
    for sel in css_selectors:
        els = soup.select(sel)
        if els:
            items = [el.get_text(" ", strip=True) for el in els[:30]]
            cleaned = [t for t in items if t]
            if cleaned:
                return cleaned
    return []


def _extract_search_cards(page: Page, base_url: str) -> list[dict[str, object]]:
    """Extract candidate job link stubs from a Naukri search result page."""
    soup = BeautifulSoup(page.content(), "lxml")
    stubs: list[dict[str, object]] = []
    for card_sel in selectors.SEARCH_JOB_CARD_SELECTORS:
        cards = soup.select(card_sel)
        if not cards:
            continue
        for card in cards:
            link_href = ""
            title = ""
            for link_sel in selectors.SEARCH_CARD_TITLE_LINK_SELECTORS:
                link_el = card.select_one(link_sel)
                if link_el is not None and link_el.get("href"):
                    link_href = str(link_el.get("href"))
                    title = link_el.get_text(" ", strip=True)
                    break
            if not link_href:
                continue

            full_url = urljoin(base_url.rstrip("/") + "/", link_href)
            stubs.append(
                {
                    "source_job_id": extract_source_job_id(full_url),
                    "job_url": full_url,
                    "title": title,
                    "company": _soup_first_text(card, selectors.SEARCH_CARD_COMPANY_SELECTORS),
                    "experience_text": _soup_first_text(card, selectors.SEARCH_CARD_EXP_SELECTORS),
                    "location": _soup_first_text(card, selectors.SEARCH_CARD_LOC_SELECTORS),
                    "posted_raw": _soup_first_text(card, selectors.SEARCH_CARD_POSTED_SELECTORS),
                    "skills": _soup_all_texts(card, selectors.SEARCH_CARD_SKILL_SELECTORS),
                }
            )
        if stubs:
            break
    return stubs


def _wait_for_any_selector(page: Page, css_selectors: tuple[str, ...], timeout_ms: int) -> None:
    """Wait once for the first visible match of any CSS selector in ``css_selectors``."""
    css_only = [s for s in css_selectors if ":has-text(" not in s]
    if not css_only:
        return
    combined = ", ".join(css_only)
    with contextlib.suppress(Exception):
        page.locator(combined).first.wait_for(state="visible", timeout=timeout_ms)


def collect_matching_jobs_for_candidate(
    browser_manager: CandidateBrowserManager,
    candidate: CandidateConfig,
    resume: ParsedResume,
    paths: CandidatePaths,
    repo: WorkspaceRepository,
    *,
    base_url: str = "https://www.naukri.com",
    headless: bool | None = None,
    max_jobs_per_search: int = 50,
    backoff_cycles: int = 3,
    reference_time: datetime | None = None,
    require_logged_in: bool = True,
    posted_within: str = "All",
    extra_role_keywords: list[str] | None = None,
    on_progress: Callable[[str, int, int], None] | None = None,
) -> CollectionResult:
    """Collect, classify, score, and store matching jobs sequentially for one candidate."""
    capped_max = min(max(1, max_jobs_per_search), 50)

    if require_logged_in:
        cand_state = repo.get_candidate_state(candidate.id)
        if cand_state is None or cand_state.login_status != "logged_in":
            run = repo.create_run(candidate.id, "collect")
            msg = (
                "Candidate is not logged in to Naukri. "
                "Complete login before collecting matching jobs."
            )
            repo.finish_run(candidate.id, run.id, status="error", error_message=msg)
            return CollectionResult(
                candidate_id=candidate.id,
                run_id=run.id,
                status="error",
                message=msg,
            )

    remaining_backoff = browser_manager.check_backoff_active(repo, candidate.id)
    if remaining_backoff > 0:
        new_rem = browser_manager.consume_backoff_cycle(repo, candidate.id)
        run = repo.create_run(candidate.id, "collect")
        msg = (
            f"Candidate '{candidate.id}' is in block backoff cooldown "
            f"({remaining_backoff} cycle(s) before check, {new_rem} remaining)."
        )
        repo.finish_run(candidate.id, run.id, status="blocked", error_message=msg)
        return CollectionResult(
            candidate_id=candidate.id,
            run_id=run.id,
            status="blocked",
            message=msg,
        )

    run = repo.create_run(candidate.id, "collect")
    base_host = urlparse(base_url).netloc

    def _run_collection() -> CollectionResult:
        page = browser_manager.open_candidate_page(
            candidate.id,
            paths.browser_profile_dir,
            headless=headless,
        )

        search_locations = candidate.preferences.locations or [""]
        discovered_stubs: list[dict[str, object]] = []
        seen_job_ids: set[str] = set()
        pages_visited = 0
        screenshots: list[str] = []

        # 1. Sequential search traversal across target roles & locations
        roles_to_search: list[str] = []
        seen_roles: set[str] = set()
        for r in [*(extra_role_keywords or []), *candidate.preferences.target_roles]:
            clean_r = r.strip()
            if clean_r and clean_r.casefold() not in seen_roles:
                seen_roles.add(clean_r.casefold())
                roles_to_search.append(clean_r)

        def _report(msg: str, done: int = 0, total: int = 0) -> None:
            if on_progress is not None:
                with contextlib.suppress(Exception):
                    on_progress(msg, done, total)

        search_queries = [
            (role, loc)
            for role in roles_to_search
            for loc in search_locations
        ]
        per_query_buckets: list[list[dict[str, object]]] = []
        query_errors = 0
        last_query_error = ""
        search_ready_selectors = (
            selectors.SEARCH_JOB_CARD_SELECTORS
            + selectors.LOGIN_USERNAME_SELECTORS
            + selectors.LOGGED_IN_SELECTORS
        )

        for q_idx, (role, loc) in enumerate(search_queries, start=1):
            search_url = selectors.build_search_url(
                base_url,
                role,
                loc,
                posted_within=posted_within,
                max_experience_years=candidate.preferences.max_experience_years,
            )
            _report(
                f"Searching Naukri ({q_idx}/{len(search_queries)}): {role} in {loc or 'All'}...",
                q_idx - 1,
                len(search_queries),
            )
            try:
                if pages_visited > 0:
                    browser_manager.sleep_between_requests()

                resp = browser_manager.navigate(
                    page,
                    search_url,
                    timeout_ms=45000,
                    content_ready_selectors=search_ready_selectors,
                )
                pages_visited += 1
                if require_logged_in and is_unauthenticated_login_page(page):
                    shot = browser_manager.capture_screenshot_on_worker(
                        paths.screenshots_dir,
                        "collect_unauthenticated",
                    )
                    if shot:
                        screenshots.append(shot)
                    repo.upsert_candidate_state(candidate.id, login_status="session_expired")
                    msg = (
                        "Naukri redirected to login during job search. "
                        "Please log in to the candidate profile first."
                    )
                    repo.finish_run(
                        candidate.id,
                        run.id,
                        status="error",
                        error_message=msg,
                        screenshot_path=shot,
                    )
                    return CollectionResult(
                        candidate_id=candidate.id,
                        run_id=run.id,
                        status="error",
                        pages_visited=pages_visited,
                        message=msg,
                        screenshot_paths=screenshots,
                    )

                _wait_for_any_selector(page, selectors.SEARCH_JOB_CARD_SELECTORS, timeout_ms=10000)

                if resp is not None and resp.status == 429:
                    shot = browser_manager.capture_screenshot_on_worker(
                        paths.screenshots_dir,
                        "collect_blocked",
                    )
                    if shot:
                        screenshots.append(shot)
                    browser_manager.record_block(
                        repo,
                        candidate.id,
                        backoff_cycles=backoff_cycles,
                    )
                    repo.finish_run(
                        candidate.id,
                        run.id,
                        status="blocked",
                        items_processed=0,
                        error_message="HTTP 429 rate limit during search.",
                        screenshot_path=shot,
                    )
                    return CollectionResult(
                        candidate_id=candidate.id,
                        run_id=run.id,
                        status="blocked",
                        pages_visited=pages_visited,
                        message=(
                            "Rate limit (HTTP 429) detected during search. "
                            "Backing off 3 cycles."
                        ),
                        screenshot_paths=screenshots,
                    )

                guard = detect_page_guard(page)
                if guard == "challenge":
                    shot = browser_manager.capture_screenshot_on_worker(
                        paths.screenshots_dir,
                        "collect_challenge",
                    )
                    if shot:
                        screenshots.append(shot)
                    repo.upsert_candidate_state(
                        candidate.id,
                        login_status="challenge",
                        challenge_screenshot_path=shot,
                    )
                    repo.finish_run(
                        candidate.id,
                        run.id,
                        status="challenge",
                        items_processed=0,
                        error_message="CAPTCHA/OTP challenge during job search.",
                        screenshot_path=shot,
                    )
                    return CollectionResult(
                        candidate_id=candidate.id,
                        run_id=run.id,
                        status="challenge",
                        pages_visited=pages_visited,
                        message=(
                            "Challenge detected during job search. "
                            "Complete verification manually."
                        ),
                        screenshot_paths=screenshots,
                    )
                if guard == "blocked":
                    shot = browser_manager.capture_screenshot_on_worker(
                        paths.screenshots_dir,
                        "collect_blocked",
                    )
                    if shot:
                        screenshots.append(shot)
                    browser_manager.record_block(
                        repo,
                        candidate.id,
                        backoff_cycles=backoff_cycles,
                    )
                    repo.finish_run(
                        candidate.id,
                        run.id,
                        status="blocked",
                        items_processed=0,
                        error_message="Access block detected during job search.",
                        screenshot_path=shot,
                    )
                    return CollectionResult(
                        candidate_id=candidate.id,
                        run_id=run.id,
                        status="blocked",
                        pages_visited=pages_visited,
                        message="Access block detected. Backing off 3 cycles.",
                        screenshot_paths=screenshots,
                    )

                bucket: list[dict[str, object]] = []
                for stub in _extract_search_cards(page, base_url):
                    jid = str(stub["source_job_id"])
                    if jid in seen_job_ids:
                        continue
                    seen_job_ids.add(jid)
                    bucket.append(stub)
                if bucket:
                    per_query_buckets.append(bucket)
            except Exception as exc:
                query_errors += 1
                last_query_error = str(exc)
                logger.warning(
                    "Search query %d/%d (%s in %s) failed for '%s': %s",
                    q_idx,
                    len(search_queries),
                    role,
                    loc or "All",
                    candidate.id,
                    exc,
                )
                shot = browser_manager.capture_screenshot_on_worker(
                    paths.screenshots_dir,
                    f"search_error_{q_idx}",
                )
                if shot:
                    screenshots.append(shot)
                _report(
                    f"Search query ({role} in {loc or 'All'}) timed out or failed; continuing...",
                    q_idx,
                    len(search_queries),
                )

        if query_errors > 0 and not per_query_buckets:
            msg = (
                f"Job search failed across {query_errors} query(ies): {last_query_error}"
            )
            repo.finish_run(
                candidate.id,
                run.id,
                status="error",
                items_processed=0,
                error_message=msg,
                screenshot_path=screenshots[0] if screenshots else None,
            )
            return CollectionResult(
                candidate_id=candidate.id,
                run_id=run.id,
                status="error",
                pages_visited=pages_visited,
                errors_count=query_errors,
                message=msg,
                screenshot_paths=screenshots,
            )

        # Interleave stubs round-robin across queries so every target role & location is covered
        idx_pos = 0
        while len(discovered_stubs) < capped_max:
            added_any = False
            for bucket in per_query_buckets:
                if idx_pos < len(bucket):
                    discovered_stubs.append(bucket[idx_pos])
                    added_any = True
                    if len(discovered_stubs) >= capped_max:
                        break
            if not added_any:
                break
            idx_pos += 1

        # Pre-filter search cards whose experience requirement already exceeds max_experience_years
        eligible_stubs: list[dict[str, object]] = []
        jobs_evaluated = 0
        jobs_kept = 0
        jobs_filtered_out = 0
        errors_count = query_errors

        for stub in discovered_stubs[:capped_max]:
            card_exp = str(stub.get("experience_text", "")).strip()
            if card_exp:
                parsed_exp = parse_experience_range(card_exp)
                if not passes_experience_filter(
                    parsed_exp,
                    candidate.preferences.max_experience_years,
                ):
                    repo.delete_job_by_source_id(candidate.id, str(stub["source_job_id"]))
                    jobs_evaluated += 1
                    jobs_filtered_out += 1
                    continue
            eligible_stubs.append(stub)

        if discovered_stubs:
            _report(
                f"Found {len(discovered_stubs)} card(s); pre-filtered {jobs_filtered_out} by "
                f"experience; inspecting {len(eligible_stubs)} eligible job page(s)...",
                0,
                len(eligible_stubs),
            )

        # 2. Sequential per-job inspection (capped at <= 50 jobs per search)
        for idx, stub in enumerate(eligible_stubs, start=1):
            job_id = str(stub["source_job_id"])
            job_url = str(stub["job_url"])
            _report(
                f"Inspecting job {idx}/{len(eligible_stubs)}: "
                f"{stub.get('company') or 'Company'} — {stub.get('title') or job_id}",
                idx - 1,
                len(eligible_stubs),
            )
            try:
                browser_manager.sleep_between_requests()
                resp = browser_manager.navigate(
                    page,
                    job_url,
                    timeout_ms=25000,
                    content_ready_selectors=selectors.DETAIL_TITLE_SELECTORS,
                )
                pages_visited += 1
                _wait_for_any_selector(page, selectors.DETAIL_TITLE_SELECTORS, timeout_ms=5000)

                if resp is not None and resp.status == 429:
                    shot = browser_manager.capture_screenshot_on_worker(
                        paths.screenshots_dir,
                        f"job_429_{job_id}",
                    )
                    if shot:
                        screenshots.append(shot)
                    browser_manager.record_block(
                        repo,
                        candidate.id,
                        backoff_cycles=backoff_cycles,
                    )
                    repo.finish_run(
                        candidate.id,
                        run.id,
                        status="blocked",
                        items_processed=jobs_kept,
                        error_message=f"HTTP 429 on job {job_id}.",
                        screenshot_path=shot,
                    )
                    return CollectionResult(
                        candidate_id=candidate.id,
                        run_id=run.id,
                        status="blocked",
                        pages_visited=pages_visited,
                        jobs_evaluated=jobs_evaluated,
                        jobs_kept=jobs_kept,
                        jobs_filtered_out=jobs_filtered_out,
                        errors_count=errors_count,
                        message="HTTP 429 rate limit encountered. Backing off for 3 cycles.",
                        screenshot_paths=screenshots,
                    )

                if resp is not None and resp.status >= 400:
                    raise RuntimeError(f"HTTP {resp.status} loading job '{job_id}'")

                guard = detect_page_guard(page)
                if guard == "challenge":
                    shot = browser_manager.capture_screenshot_on_worker(
                        paths.screenshots_dir,
                        "job_challenge",
                    )
                    if shot:
                        screenshots.append(shot)
                    repo.upsert_candidate_state(
                        candidate.id,
                        login_status="challenge",
                        challenge_screenshot_path=shot,
                    )
                    repo.finish_run(
                        candidate.id,
                        run.id,
                        status="challenge",
                        items_processed=jobs_kept,
                        error_message="Challenge page encountered while reading job details.",
                        screenshot_path=shot,
                    )
                    return CollectionResult(
                        candidate_id=candidate.id,
                        run_id=run.id,
                        status="challenge",
                        pages_visited=pages_visited,
                        jobs_evaluated=jobs_evaluated,
                        jobs_kept=jobs_kept,
                        jobs_filtered_out=jobs_filtered_out,
                        errors_count=errors_count,
                        message=(
                            "CAPTCHA/OTP challenge encountered. "
                            "Complete it manually to resume."
                        ),
                        screenshot_paths=screenshots,
                    )
                if guard == "blocked":
                    shot = browser_manager.capture_screenshot_on_worker(
                        paths.screenshots_dir,
                        "job_blocked",
                    )
                    if shot:
                        screenshots.append(shot)
                    browser_manager.record_block(
                        repo,
                        candidate.id,
                        backoff_cycles=backoff_cycles,
                    )
                    repo.finish_run(
                        candidate.id,
                        run.id,
                        status="blocked",
                        items_processed=jobs_kept,
                        error_message="Access block encountered while reading job details.",
                        screenshot_path=shot,
                    )
                    return CollectionResult(
                        candidate_id=candidate.id,
                        run_id=run.id,
                        status="blocked",
                        pages_visited=pages_visited,
                        jobs_evaluated=jobs_evaluated,
                        jobs_kept=jobs_kept,
                        jobs_filtered_out=jobs_filtered_out,
                        errors_count=errors_count,
                        message="Access block encountered. Backing off for 3 cycles.",
                        screenshot_paths=screenshots,
                    )

                page_html = page.content()
                detail_soup = BeautifulSoup(page_html, "lxml")

                title = _soup_first_text(detail_soup, selectors.DETAIL_TITLE_SELECTORS) or str(
                    stub.get("title", "")
                )
                company = _soup_first_text(
                    detail_soup,
                    selectors.DETAIL_COMPANY_SELECTORS,
                ) or str(stub.get("company", ""))
                exp_text = _soup_first_text(detail_soup, selectors.DETAIL_EXP_SELECTORS) or str(
                    stub.get("experience_text", "")
                )
                location = _soup_first_text(detail_soup, selectors.DETAIL_LOC_SELECTORS) or str(
                    stub.get("location", "")
                )
                posted_raw = _soup_first_text(
                    detail_soup,
                    selectors.DETAIL_POSTED_SELECTORS,
                ) or str(stub.get("posted_raw", ""))
                description = _soup_first_text(
                    detail_soup,
                    selectors.DETAIL_DESCRIPTION_SELECTORS,
                )
                detail_skills = _soup_all_texts(detail_soup, selectors.DETAIL_SKILLS_SELECTORS)
                skills = detail_skills or list(stub.get("skills") or [])  # type: ignore[arg-type]

                if not title or not company:
                    raise ValueError(f"Missing title or company on job page '{job_id}'")

                apply_type = classify_html_fragment(page_html, base_host=base_host)
                if apply_type == "unknown":
                    apply_type = classify_job_page(page, base_host=base_host)
                posted_info = parse_posted_time(posted_raw, reference_time=reference_time)

                match_res = score_job_against_candidate(
                    JobMatchInput(
                        title=title,
                        company=company,
                        location=location,
                        experience_text=exp_text,
                        skills=skills,
                        description_snippet=description,
                    ),
                    resume,
                    candidate,
                )
                jobs_evaluated += 1

                if match_res.passed_threshold:
                    repo.upsert_job(
                        candidate.id,
                        {
                            "source_job_id": job_id,
                            "title": title,
                            "company": company,
                            "location": location,
                            "experience_text": exp_text,
                            "min_exp_years": match_res.experience_range.min_years,
                            "max_exp_years": match_res.experience_range.max_years,
                            "skills": skills,
                            "description_snippet": description[:2000],
                            "job_url": job_url,
                            "apply_type": apply_type,
                            "match_score": match_res.total_score,
                            "score_breakdown": match_res.breakdown,
                            "posted_date": posted_info.posted_date,
                            "posted_time_raw": posted_info.posted_time_raw,
                            "posted_time_approx": posted_info.posted_time_approx,
                            "is_posted_time_approx": posted_info.is_posted_time_approx,
                            "run_id": run.id,
                        },
                    )
                    jobs_kept += 1
                else:
                    repo.delete_job_by_source_id(candidate.id, job_id)
                    jobs_filtered_out += 1

            except Exception as exc:
                errors_count += 1
                logger.warning("Failed processing job '%s' for '%s': %s", job_id, candidate.id, exc)
                shot = browser_manager.capture_screenshot_on_worker(
                    paths.screenshots_dir,
                    f"job_error_{job_id}",
                )
                if shot:
                    screenshots.append(shot)

        browser_manager.reset_block_state(repo, candidate.id)
        final_status: Literal["success", "partial"] = "partial" if errors_count > 0 else "success"
        repo.finish_run(
            candidate.id,
            run.id,
            status=final_status,
            items_processed=jobs_kept,
            error_message=(
                f"{errors_count} search/job error(s) occurred during collection."
                if errors_count > 0
                else None
            ),
            screenshot_path=screenshots[0] if screenshots else None,
        )
        return CollectionResult(
            candidate_id=candidate.id,
            run_id=run.id,
            status=final_status,
            pages_visited=pages_visited,
            jobs_evaluated=jobs_evaluated,
            jobs_kept=jobs_kept,
            jobs_filtered_out=jobs_filtered_out,
            errors_count=errors_count,
            message=(
                f"Evaluated {jobs_evaluated} jobs; kept {jobs_kept} matching "
                f"(> {candidate.preferences.min_match_score}%), filtered {jobs_filtered_out}, "
                f"errors {errors_count}."
            ),
            screenshot_paths=screenshots,
        )

    try:
        return browser_manager.run_task(_run_collection)
    except Exception as exc:
        logger.exception("Collection run crashed for '%s': %s", candidate.id, exc)
        repo.finish_run(candidate.id, run.id, status="error", error_message=str(exc))
        return CollectionResult(
            candidate_id=candidate.id,
            run_id=run.id,
            status="error",
            message=f"Job collection failed: {exc}",
        )

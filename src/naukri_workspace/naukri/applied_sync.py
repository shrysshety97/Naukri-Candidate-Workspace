"""Naukri Applied Jobs page reader for syncing application statuses."""

from __future__ import annotations

import contextlib
import logging
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from pydantic import BaseModel

from naukri_workspace.config.models import CandidateConfig, CandidatePaths
from naukri_workspace.db.models import utcnow
from naukri_workspace.db.repository import WorkspaceRepository
from naukri_workspace.naukri import selectors
from naukri_workspace.naukri.auth import detect_page_guard, is_unauthenticated_login_page
from naukri_workspace.naukri.browser import CandidateBrowserManager
from naukri_workspace.naukri.collector import extract_source_job_id
from naukri_workspace.tracker.reminders import compute_follow_up_date

logger = logging.getLogger(__name__)


class SyncResult(BaseModel):
    """Outcome of syncing a candidate's Applied Jobs page from Naukri."""

    candidate_id: str
    run_id: int
    status: Literal["success", "challenge", "blocked", "error"]
    rows_found: int = 0
    applications_created: int = 0
    statuses_updated: int = 0
    message: str = ""
    screenshot_path: str | None = None


def normalize_naukri_status(raw_status: str) -> str:
    """Normalize Naukri status labels into workspace tracker statuses."""
    cleaned = (raw_status or "").strip().casefold()
    if not cleaned:
        return "applied"
    if (
        "not shortlisted" in cleaned
        or "not selected" in cleaned
        or "reject" in cleaned
        or "declined" in cleaned
        or "closed" in cleaned
    ):
        return "rejected"
    if "shortlist" in cleaned or "interview" in cleaned or "selected" in cleaned:
        return "shortlisted"
    if "view" in cleaned or "seen" in cleaned:
        return "viewed"
    if "no response" in cleaned:
        return "no response"
    return "applied"


def _parse_applied_date(raw_date: str) -> datetime:
    cleaned = (raw_date or "").strip()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d", "%d %b %Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(cleaned, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    return utcnow()


def _extract_applied_rows(html: str, base_url: str) -> list[dict[str, str]]:
    soup = BeautifulSoup(html, "lxml")
    rows: list[dict[str, str]] = []

    for row_sel in selectors.APPLIED_ROW_SELECTORS:
        matched_rows = soup.select(row_sel)
        if not matched_rows:
            continue
        for row_el in matched_rows:
            role = ""
            job_href = ""
            for sel in selectors.APPLIED_ROW_TITLE_SELECTORS:
                el = row_el.select_one(sel)
                if el is not None:
                    role = el.get_text(" ", strip=True)
                    if el.get("href"):
                        job_href = str(el.get("href"))
                    else:
                        nested = el.select_one("a[href]")
                        if nested is not None and nested.get("href"):
                            job_href = str(nested.get("href"))
                    if role:
                        break
            if not job_href:
                any_link = row_el.select_one("a[href]")
                if any_link is not None and any_link.get("href"):
                    job_href = str(any_link.get("href"))

            company = ""
            for sel in selectors.APPLIED_ROW_COMPANY_SELECTORS:
                el = row_el.select_one(sel)
                if el is not None:
                    company = el.get_text(" ", strip=True)
                    if company:
                        break

            raw_status = ""
            for sel in selectors.APPLIED_ROW_STATUS_SELECTORS:
                el = row_el.select_one(sel)
                if el is not None:
                    raw_status = el.get_text(" ", strip=True)
                    if raw_status:
                        break

            raw_date = ""
            for sel in selectors.APPLIED_ROW_DATE_SELECTORS:
                el = row_el.select_one(sel)
                if el is not None:
                    raw_date = el.get_text(" ", strip=True)
                    if raw_date:
                        break

            if not role and not company:
                continue

            full_url = (
                urljoin(base_url.rstrip("/") + "/", job_href)
                if job_href
                else f"{base_url.rstrip('/')}/applied/{abs(hash((company, role)))}"
            )
            rows.append(
                {
                    "source_job_id": extract_source_job_id(full_url),
                    "role": role or "Unknown Role",
                    "company": company or "Unknown Company",
                    "job_url": full_url,
                    "raw_status": raw_status,
                    "status": normalize_naukri_status(raw_status),
                    "raw_date": raw_date,
                }
            )
        if rows:
            break
    return rows


def sync_applied_jobs(
    browser_manager: CandidateBrowserManager,
    candidate: CandidateConfig,
    paths: CandidatePaths,
    repo: WorkspaceRepository,
    *,
    base_url: str = "https://www.naukri.com",
    follow_up_days: int = 7,
    headless: bool | None = None,
    backoff_cycles: int = 3,
    require_logged_in: bool = True,
) -> SyncResult:
    """Read this candidate's Applied Jobs page on Naukri and sync statuses with audit history."""
    if require_logged_in:
        cand_state = repo.get_candidate_state(candidate.id)
        if cand_state is None or cand_state.login_status != "logged_in":
            run = repo.create_run(candidate.id, "sync")
            msg = "Candidate is not logged in to Naukri. Log in before syncing Applied Jobs."
            repo.finish_run(candidate.id, run.id, status="error", error_message=msg)
            return SyncResult(candidate_id=candidate.id, run_id=run.id, status="error", message=msg)
    remaining_backoff = browser_manager.check_backoff_active(repo, candidate.id)
    if remaining_backoff > 0:
        new_rem = browser_manager.consume_backoff_cycle(repo, candidate.id)
        run = repo.create_run(candidate.id, "sync")
        msg = (
            f"Candidate '{candidate.id}' is in block backoff cooldown "
            f"({remaining_backoff} cycle(s) before check, {new_rem} remaining)."
        )
        repo.finish_run(candidate.id, run.id, status="blocked", error_message=msg)
        return SyncResult(candidate_id=candidate.id, run_id=run.id, status="blocked", message=msg)

    run = repo.create_run(candidate.id, "sync")

    def _run_sync() -> SyncResult:
        page = browser_manager.open_candidate_page(
            candidate.id,
            paths.browser_profile_dir,
            headless=headless,
        )
        sync_url = f"{base_url.rstrip('/')}/{selectors.APPLIED_JOBS_URL_PATH.lstrip('/')}"
        resp = browser_manager.navigate(
            page,
            sync_url,
            timeout_ms=30000,
            content_ready_selectors=selectors.APPLIED_ROW_SELECTORS
            + selectors.LOGIN_USERNAME_SELECTORS,
        )
        if require_logged_in and is_unauthenticated_login_page(page):
            shot = browser_manager.capture_screenshot_on_worker(
                paths.screenshots_dir,
                "sync_unauthenticated",
            )
            repo.upsert_candidate_state(candidate.id, login_status="session_expired")
            msg = "Redirected to Naukri login page while syncing Applied Jobs."
            repo.finish_run(
                candidate.id,
                run.id,
                status="error",
                error_message=msg,
                screenshot_path=shot,
            )
            return SyncResult(
                candidate_id=candidate.id,
                run_id=run.id,
                status="error",
                message=msg,
                screenshot_path=shot,
            )
        with contextlib.suppress(Exception):
            page.locator(", ".join(selectors.APPLIED_ROW_SELECTORS)).first.wait_for(
                state="visible",
                timeout=4000,
            )

        if resp is not None and resp.status == 429:
            shot = browser_manager.capture_screenshot_on_worker(paths.screenshots_dir, "sync_429")
            browser_manager.record_block(repo, candidate.id, backoff_cycles=backoff_cycles)
            repo.finish_run(
                candidate.id,
                run.id,
                status="blocked",
                error_message="HTTP 429 during applied jobs sync.",
                screenshot_path=shot,
            )
            return SyncResult(
                candidate_id=candidate.id,
                run_id=run.id,
                status="blocked",
                message="Rate limit (HTTP 429) while syncing Applied Jobs. Backing off 3 cycles.",
                screenshot_path=shot,
            )

        guard = detect_page_guard(page)
        if guard == "challenge":
            shot = browser_manager.capture_screenshot_on_worker(
                paths.screenshots_dir,
                "sync_challenge",
            )
            repo.upsert_candidate_state(
                candidate.id,
                login_status="challenge",
                challenge_screenshot_path=shot,
            )
            repo.finish_run(
                candidate.id,
                run.id,
                status="challenge",
                error_message="CAPTCHA/OTP challenge during Applied Jobs sync.",
                screenshot_path=shot,
            )
            return SyncResult(
                candidate_id=candidate.id,
                run_id=run.id,
                status="challenge",
                message="Challenge detected while reading Applied Jobs. Complete it manually.",
                screenshot_path=shot,
            )
        if guard == "blocked":
            shot = browser_manager.capture_screenshot_on_worker(
                paths.screenshots_dir,
                "sync_blocked",
            )
            browser_manager.record_block(repo, candidate.id, backoff_cycles=backoff_cycles)
            repo.finish_run(
                candidate.id,
                run.id,
                status="blocked",
                error_message="Access block during Applied Jobs sync.",
                screenshot_path=shot,
            )
            return SyncResult(
                candidate_id=candidate.id,
                run_id=run.id,
                status="blocked",
                message="Access block during Applied Jobs sync. Backing off 3 cycles.",
                screenshot_path=shot,
            )

        rows = _extract_applied_rows(page.content(), base_url)
        existing_apps = repo.list_applications(candidate.id)
        by_source_id = {app.source_job_id: app for app in existing_apps}
        by_company_role = {
            (app.company.casefold(), app.role.casefold()): app for app in existing_apps
        }

        created_count = 0
        updated_count = 0
        now_ts = utcnow()

        for row in rows:
            source_id = row["source_job_id"]
            new_status = row["status"]
            matched = by_source_id.get(source_id) or by_company_role.get(
                (row["company"].casefold(), row["role"].casefold())
            )
            if matched is None:
                applied_ts = _parse_applied_date(row["raw_date"])
                follow_up_dt = compute_follow_up_date(applied_ts, follow_up_days)
                app_row, created = repo.create_or_get_application(
                    candidate.id,
                    source_job_id=source_id,
                    company=row["company"],
                    role=row["role"],
                    job_url=row["job_url"],
                    applied_at=applied_ts,
                    status=new_status,
                    follow_up_date=follow_up_dt,
                    source="naukri_sync",
                    notes=f"Synced from Naukri ({row['raw_status'] or new_status})",
                )
                if created:
                    created_count += 1
                    by_source_id[source_id] = app_row
            else:
                prev_status = matched.status
                repo.update_application(
                    candidate.id,
                    matched.id,
                    new_status=new_status,
                    source="naukri_sync",
                    history_note=f"Synced from Naukri ({row['raw_status'] or new_status})",
                    checked_at=now_ts,
                )
                if new_status != prev_status:
                    updated_count += 1

        repo.upsert_candidate_state(candidate.id, last_sync_at=now_ts)
        browser_manager.reset_block_state(repo, candidate.id)
        repo.finish_run(
            candidate.id,
            run.id,
            status="success",
            items_processed=len(rows),
        )
        return SyncResult(
            candidate_id=candidate.id,
            run_id=run.id,
            status="success",
            rows_found=len(rows),
            applications_created=created_count,
            statuses_updated=updated_count,
            message=(
                f"Synced {len(rows)} Applied Jobs row(s): "
                f"{updated_count} status update(s), {created_count} new record(s)."
            ),
        )

    try:
        return browser_manager.run_task(_run_sync)
    except Exception as exc:
        logger.exception("Applied jobs sync error for '%s': %s", candidate.id, exc)
        repo.finish_run(candidate.id, run.id, status="error", error_message=str(exc))
        return SyncResult(
            candidate_id=candidate.id,
            run_id=run.id,
            status="error",
            message=f"Sync failed: {exc}",
        )

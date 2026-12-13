"""Sidebar candidate selector and 5-step automatic activation workflow."""

from __future__ import annotations

from datetime import UTC, datetime

import streamlit as st

from naukri_workspace.config import (
    CandidateConfig,
    ConfigValidationError,
    CredentialResolutionError,
    ensure_candidate_dirs,
    get_candidate_by_id,
    list_enabled_candidates,
    load_candidates_config,
    resolve_credentials,
)
from naukri_workspace.db import WorkspaceRepository
from naukri_workspace.naukri import (
    AuthResult,
    CandidateBrowserManager,
    login_candidate,
    resume_after_manual_challenge,
)
from naukri_workspace.resume import (
    ParsedResume,
    ResumeNotFoundError,
    ResumeParseError,
    extract_experience_years,
    extract_titles,
    find_newest_resume,
    parse_resume_file,
    should_reparse,
)
from naukri_workspace.settings import AppSettings
from naukri_workspace.ui.state import clear_candidate_session_state


def _resume_from_db_row(candidate_id: str, repo: WorkspaceRepository) -> ParsedResume | None:
    row = repo.get_resume_profile(candidate_id)
    if row is None:
        return None
    return ParsedResume(
        candidate_id=row.candidate_id,
        file_path=row.file_path,
        file_name=row.file_name,
        file_mtime=row.file_mtime,
        raw_text=row.raw_text,
        raw_text_hash=row.raw_text_hash,
        skills=list(row.skills_json or []),
        education=list(row.education_json or []),
        experience_years=float(row.experience_years),
        titles=list(row.titles_json or []),
        parsed_at=row.parsed_at or datetime.now(UTC),
    )


def activate_candidate_workflow(
    candidate_id: str,
    *,
    settings: AppSettings,
    repo: WorkspaceRepository,
    browser_manager: CandidateBrowserManager,
    auto_login: bool,
    force_reparse: bool = False,
) -> None:
    """Execute the 5-step candidate activation flow with per-step status reporting."""
    steps: list[tuple[str, str, str]] = []

    with st.status(f"Switching workspace to {candidate_id}...", expanded=True) as status_box:
        # Step 1: Clear previous candidate state
        st.write("1. Clearing previous candidate state...")
        clear_candidate_session_state()
        browser_manager.close_candidate_context()
        st.session_state["active_candidate_id"] = candidate_id
        steps.append(("1. Clear previous state", "done", "Cleared state and closed prior browser"))

        # Step 2: Load & validate candidate config
        st.write("2. Loading and validating candidate configuration...")
        try:
            config_loaded = load_candidates_config(settings.resolved_candidates_config_path())
            candidate = get_candidate_by_id(config_loaded, candidate_id)
            paths = ensure_candidate_dirs(candidate, settings.project_root)
            st.session_state["candidate_paths"] = paths
            steps.append(
                ("2. Load & validate config", "done", f"Validated {candidate.display_name}")
            )
        except ConfigValidationError as exc:
            msg = f"Configuration error: {exc}"
            steps.append(("2. Load & validate config", "error", msg))
            st.session_state["candidate_pipeline_steps"] = steps
            st.session_state["candidate_switch_error"] = msg
            status_box.update(label="Configuration validation failed", state="error")
            return

        # Step 3: Resolve credentials in memory only
        st.write("3. Resolving credentials in memory...")
        try:
            creds = resolve_credentials(candidate)
            st.session_state["candidate_creds_warning"] = creds.used_plaintext_fallback
            st.session_state["candidate_masked_username"] = creds.masked_username
            src_msg = (
                "Resolved from environment variable"
                if creds.source == "env"
                else "Resolved from JSON fallback (plaintext warning)"
            )
            steps.append(("3. Resolve credentials", "done", src_msg))
        except CredentialResolutionError as exc:
            msg = str(exc)
            steps.append(("3. Resolve credentials", "error", msg))
            st.session_state["candidate_pipeline_steps"] = steps
            st.session_state["candidate_switch_error"] = msg
            status_box.update(label="Credential resolution failed", state="error")
            return

        # Step 4: Find and parse newest resume (cache by candidate_id + mtime)
        st.write("4. Finding newest resume and checking parse cache...")
        try:
            newest_resume = find_newest_resume(paths.resume_dir)
            existing_profile = repo.get_resume_profile(candidate.id)
            needs_parser_refresh = existing_profile is not None and (
                "\x00" in (existing_profile.raw_text or "")
                or (
                    existing_profile.experience_years == 0.0
                    and extract_experience_years(existing_profile.raw_text) > 0.0
                )
                or set(extract_titles(existing_profile.raw_text))
                != set(existing_profile.titles_json or [])
            )
            if (
                not force_reparse
                and not needs_parser_refresh
                and existing_profile is not None
                and not should_reparse(
                    existing_profile.file_path,
                    existing_profile.file_mtime,
                    newest_resume,
                )
            ):
                parsed_resume = _resume_from_db_row(candidate.id, repo)
                cached_hit = True
                resume_msg = f"Cached profile reused ({newest_resume.name})"
            else:
                parsed_resume = parse_resume_file(candidate.id, newest_resume)
                repo.upsert_resume_profile(parsed_resume)
                cached_hit = False
                resume_msg = f"Parsed {newest_resume.name} ({len(parsed_resume.skills)} skills)"
            if parsed_resume is not None:
                repo.rescore_candidate_jobs(candidate, parsed_resume)
            st.session_state["candidate_parsed_resume"] = parsed_resume
            st.session_state["candidate_resume_cached"] = cached_hit
            steps.append(("4. Find & parse resume", "done", resume_msg))
        except (ResumeNotFoundError, ResumeParseError) as exc:
            msg = str(exc)
            steps.append(("4. Find & parse resume", "error", msg))
            st.session_state["candidate_parsed_resume"] = _resume_from_db_row(candidate.id, repo)
            st.session_state["candidate_switch_error"] = msg

        # Step 5: Automatic Naukri login using candidate's isolated browser profile
        if auto_login:
            st.write("5. Signing in to Naukri (reusing saved profile session if valid)...")
            auth_res = login_candidate(
                browser_manager,
                candidate,
                creds,
                paths,
                repo,
                base_url=settings.naukri_base_url,
                headless=settings.playwright_headless,
                backoff_cycles=settings.block_backoff_cycles,
            )
            st.session_state["candidate_auth_result"] = auth_res
            step_state = "done" if auth_res.status == "logged_in" else auth_res.status
            steps.append(("5. Naukri session/login", step_state, auth_res.message))
        else:
            existing_state = repo.get_candidate_state(candidate.id)
            if existing_state is None:
                repo.upsert_candidate_state(
                    candidate.id,
                    display_name=candidate.display_name,
                    masked_username=creds.masked_username,
                    login_status="session_expired",
                )
            st.session_state["candidate_auth_result"] = AuthResult(
                candidate_id=candidate.id,
                status=(
                    existing_state.login_status  # type: ignore[arg-type]
                    if existing_state
                    and existing_state.login_status
                    in {"logged_in", "session_expired", "challenge", "blocked", "error"}
                    else "session_expired"
                ),
                message="Auto-login disabled; skipped automatic login.",
            )
            steps.append(("5. Naukri session/login", "skipped", "AUTO_LOGIN_ON_SELECT is off"))

        st.session_state["candidate_pipeline_steps"] = steps
        has_err = any(
            status in {"error", "session_expired", "challenge", "blocked"}
            for _, status, _ in steps
        )
        status_box.update(
            label=f"Workspace ready for {candidate.display_name}",
            state="error" if has_err else "complete",
        )


def render_sidebar(
    settings: AppSettings,
    repo: WorkspaceRepository,
    browser_manager: CandidateBrowserManager,
) -> CandidateConfig | None:
    """Render candidate switcher, 5-step activation status, and challenge resume controls."""
    with st.sidebar:
        st.header(":material/work: Naukri Workspace")

        cfg_path = settings.resolved_candidates_config_path()
        try:
            config = load_candidates_config(cfg_path)
        except ConfigValidationError as exc:
            st.error(str(exc), title="Candidate configuration issue")
            st.caption(
                f"Expected file: `{cfg_path}` (see `config/candidates.example.json`)."
            )
            return None

        enabled_candidates = list_enabled_candidates(config)
        if not enabled_candidates:
            st.warning("No enabled candidates found in configuration.", title="No candidates")
            return None

        by_id = {cand.id: cand for cand in enabled_candidates}
        options = [cand.id for cand in enabled_candidates]

        auto_login = st.toggle(
            "Auto-login on candidate select",
            value=settings.auto_login_on_select,
            key="auto_login_toggle",
            help="Automatically reuse saved Naukri profile session or log in when switching.",
        )

        selected_id = st.selectbox(
            "Select candidate",
            options=options,
            format_func=lambda cid: f"{by_id[cid].display_name} ({cid})",
            key="sidebar_candidate_select",
            help="Type to search across enabled candidates.",
        )

        active_candidate = by_id[selected_id]
        retrigger = st.button(
            "Re-run setup & login",
            icon=":material/refresh:",
            key="btn_rerun_setup",
            width="stretch",
        )

        if st.session_state.get("active_candidate_id") != selected_id or retrigger:
            activate_candidate_workflow(
                selected_id,
                settings=settings,
                repo=repo,
                browser_manager=browser_manager,
                auto_login=auto_login,
                force_reparse=retrigger,
            )

        if st.session_state.get("candidate_creds_warning"):
            st.warning(
                "Password was loaded from plaintext JSON `password`. "
                "Prefer setting the environment variable in `password_env`.",
                title="Plaintext credential warning",
            )

        if err := st.session_state.get("candidate_switch_error"):
            st.error(err, title="Setup warning")

        st.divider()
        st.subheader("Activation steps")
        for label, status, detail in st.session_state.get("candidate_pipeline_steps", []):
            if status == "done":
                st.markdown(f":green[:material/check_circle:] **{label}**  \n{detail}")
            elif status == "skipped":
                st.markdown(f":gray[:material/pause_circle:] **{label}**  \n{detail}")
            elif status == "challenge":
                st.markdown(f":orange[:material/security:] **{label}**  \n{detail}")
            else:
                st.markdown(f":red[:material/error:] **{label}**  \n{detail}")

        auth_res: AuthResult | None = st.session_state.get("candidate_auth_result")
        cand_state = repo.get_candidate_state(active_candidate.id)
        in_challenge = (auth_res is not None and auth_res.status == "challenge") or (
            cand_state is not None and cand_state.login_status == "challenge"
        )
        if in_challenge:
            st.divider()
            st.warning(
                "A CAPTCHA, OTP, or security verification page appeared. "
                "Complete it manually in the opened browser window, then click below.",
                title="Manual verification required",
            )
            shot = (
                (auth_res.screenshot_path if auth_res else None)
                or (cand_state.challenge_screenshot_path if cand_state else None)
            )
            if shot:
                st.image(shot, alt="Challenge screenshot", width="stretch")
                st.caption(f"Saved screenshot: `{shot}`")

            if st.button(
                "I've completed it",
                type="primary",
                icon=":material/verified_user:",
                key="btn_challenge_completed",
                width="stretch",
            ):
                paths = ensure_candidate_dirs(active_candidate, settings.project_root)
                creds = resolve_credentials(active_candidate)
                resumed = resume_after_manual_challenge(
                    browser_manager,
                    active_candidate,
                    creds,
                    paths,
                    repo,
                    base_url=settings.naukri_base_url,
                )
                st.session_state["candidate_auth_result"] = resumed
                st.rerun()

        st.caption(
            f"Safety mode: sequential 3–8s delays, max {settings.max_jobs_per_search} jobs/search, "
            "no auto-apply."
        )

    return active_candidate

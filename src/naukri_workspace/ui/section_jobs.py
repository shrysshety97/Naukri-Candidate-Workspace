"""Section 2: Matched jobs tabs, search & filters, score breakdown, manual apply, exports."""

from __future__ import annotations

import queue
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import streamlit as st

from naukri_workspace.config import CandidateConfig, ensure_candidate_dirs
from naukri_workspace.db import Job, WorkspaceRepository
from naukri_workspace.matching import format_score_breakdown, is_legacy_breakdown
from naukri_workspace.naukri import (
    CandidateBrowserManager,
    collect_matching_jobs_for_candidate,
)
from naukri_workspace.resume import ParsedResume
from naukri_workspace.settings import AppSettings
from naukri_workspace.tracker import DEFAULT_FOLLOW_UP_DAYS, mark_job_as_applied
from naukri_workspace.ui.filtering import (
    APPLY_TYPE_LABELS,
    JobFilterCriteria,
    extract_location_options,
    filter_jobs,
    jobs_to_dataframe,
    split_jobs_by_apply_type,
    summarize_filter_drop_reasons,
)


def _render_job_table(jobs: Sequence[Job], tab_key: str) -> None:
    if not jobs:
        st.info("No matching jobs in this category under the active filters.")
        return

    df = jobs_to_dataframe(jobs)
    st.dataframe(
        df,
        key=f"jobs_df_{tab_key}",
        hide_index=True,
        alt=f"Matched jobs table ({tab_key})",
        column_config={
            "Match Score %": st.column_config.ProgressColumn(
                "Match Score %",
                min_value=0,
                max_value=100,
                format="%.1f%%",
                help="0-100 = Job Designation (70) + Experience Fit (30)",
            ),
            "Job Link": st.column_config.LinkColumn("Job Link", display_text="Open"),
            "Score Breakdown": st.column_config.TextColumn(
                "Score Breakdown",
                help="Component breakdown stored per job.",
            ),
        },
        width="stretch",
    )


def _render_export_panel(
    candidate: CandidateConfig,
    filtered_jobs: Sequence[Job],
    settings: AppSettings,
) -> None:
    """Render Excel & CSV export buttons (wired cleanly to export package)."""
    from naukri_workspace.export import (
        export_combined_csv_bytes,
        export_filtered_csv_bytes,
        export_matched_jobs_workbook,
    )

    paths = ensure_candidate_dirs(candidate, settings.project_root)

    with st.container(border=True):
        st.subheader("Export matched jobs")
        st.caption(
            "Exports strictly reflect the current search and filters for "
            f"**{candidate.display_name}** only."
        )

        csv_view = st.segmented_control(
            "Filtered CSV view",
            options=["all", "direct", "bot", "external", "unknown"],
            default="all",
            format_func=lambda k: "All filtered" if k == "all" else APPLY_TYPE_LABELS[k],
            key="export_csv_view_mode",
        ) or "all"
        view_type_arg = None if csv_view == "all" else csv_view

        col_btn, col_dl_xlsx, col_dl_csv, col_dl_combined = st.columns(4)
        with col_btn:
            if st.button(
                "Export matched jobs",
                icon=":material/download:",
                type="primary",
                key="btn_export_matched_jobs",
                width="stretch",
            ):
                workbook_path = export_matched_jobs_workbook(
                    filtered_jobs,
                    output_dir=paths.exports_dir,
                    candidate_id=candidate.id,
                )
                filtered_csv_path = paths.exports_dir / f"{candidate.id}_filtered_jobs.csv"
                combined_csv_path = paths.exports_dir / f"{candidate.id}_combined_jobs.csv"
                filtered_csv_path.write_bytes(
                    export_filtered_csv_bytes(
                        filtered_jobs,
                        candidate_id=candidate.id,
                        view_apply_type=view_type_arg,
                    )
                )
                combined_csv_path.write_bytes(
                    export_combined_csv_bytes(
                        filtered_jobs,
                        candidate_id=candidate.id,
                    )
                )
                st.session_state["last_export_bundle"] = {
                    "xlsx_path": str(workbook_path),
                    "filtered_csv_path": str(filtered_csv_path),
                    "combined_csv_path": str(combined_csv_path),
                    "count": len(filtered_jobs),
                }
                st.success(f"Generated Excel & CSV exports ({len(filtered_jobs)} jobs).")

        xlsx_bytes = export_matched_jobs_workbook(
            filtered_jobs,
            output_dir=paths.exports_dir,
            candidate_id=candidate.id,
            write_to_disk=False,
        )
        bundle = st.session_state.get("last_export_bundle")
        xlsx_name = (
            Path(bundle["xlsx_path"]).name
            if bundle
            else f"{candidate.id}_matched_jobs.xlsx"
        )

        with col_dl_xlsx:
            st.download_button(
                "Download Excel (.xlsx)",
                data=xlsx_bytes,
                file_name=xlsx_name,
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                key="dl_matched_xlsx",
                width="stretch",
            )
        with col_dl_csv:
            st.download_button(
                "Download Filtered CSV",
                data=export_filtered_csv_bytes(
                    filtered_jobs,
                    candidate_id=candidate.id,
                    view_apply_type=view_type_arg,
                ),
                file_name=f"{candidate.id}_filtered_jobs.csv",
                mime="text/csv",
                key="dl_filtered_csv",
                width="stretch",
            )
        with col_dl_combined:
            st.download_button(
                "Download Combined CSV",
                data=export_combined_csv_bytes(
                    filtered_jobs,
                    candidate_id=candidate.id,
                ),
                file_name=f"{candidate.id}_combined_jobs.csv",
                mime="text/csv",
                key="dl_combined_csv",
                width="stretch",
            )


def render_section_jobs(
    candidate: CandidateConfig,
    settings: AppSettings,
    repo: WorkspaceRepository,
    browser_manager: CandidateBrowserManager,
) -> None:
    """Render Section 2: job collection, search & filters, 4 tabs, breakdown & export."""
    st.header("2. Matched jobs")

    parsed_resume: ParsedResume | None = st.session_state.get("candidate_parsed_resume")
    cand_state = repo.get_candidate_state(candidate.id)
    is_logged_in = cand_state is not None and cand_state.login_status == "logged_in"

    header_cols = st.columns([2, 1, 1], vertical_alignment="bottom")
    with header_cols[0]:
        st.caption(
            f"Showing jobs strictly matching > {candidate.preferences.min_match_score:g}% "
            f"and min required experience ≤ {candidate.preferences.max_experience_years:g} yrs. "
            "Sequential 3–8s delay applies per eligible job page."
        )
    with header_cols[1]:
        max_pages = int(
            st.number_input(
                "Max pages/search (≤50)",
                min_value=5,
                max_value=50,
                value=min(20, settings.max_jobs_per_search),
                step=5,
                key="collect_max_pages",
            )
        )
    with header_cols[2]:
        find_disabled = parsed_resume is None or not is_logged_in
        if st.button(
            "Find matching jobs",
            type="primary",
            icon=":material/search:",
            key="btn_find_jobs",
            disabled=find_disabled,
            width="stretch",
        ):
            assert parsed_resume is not None
            paths = ensure_candidate_dirs(candidate, settings.project_root)
            active_posted_within = st.session_state.get("job_posted_within") or "All"
            with st.status("Collecting & scoring matching jobs...", expanded=True) as status_box:
                progress_bar = st.progress(0.0, text="Starting sequential job discovery...")
                status_text = st.empty()
                progress_q: queue.SimpleQueue[tuple[str, int, int]] = queue.SimpleQueue()

                def _on_progress(msg: str, done: int, total: int) -> None:
                    progress_q.put((msg, done, total))

                with ThreadPoolExecutor(max_workers=1) as runner:
                    fut = runner.submit(
                        collect_matching_jobs_for_candidate,
                        browser_manager,
                        candidate,
                        parsed_resume,
                        paths,
                        repo,
                        base_url=settings.naukri_base_url,
                        headless=settings.playwright_headless,
                        max_jobs_per_search=max_pages,
                        backoff_cycles=settings.block_backoff_cycles,
                        posted_within=active_posted_within,
                        on_progress=_on_progress,
                    )
                    while not fut.done():
                        while not progress_q.empty():
                            msg, done, total = progress_q.get_nowait()
                            status_text.write(msg)
                            if total > 0:
                                progress_bar.progress(min(1.0, done / total), text=msg)
                        time.sleep(0.15)
                    while not progress_q.empty():
                        msg, done, total = progress_q.get_nowait()
                        status_text.write(msg)
                        if total > 0:
                            progress_bar.progress(min(1.0, done / total), text=msg)
                    collect_res = fut.result()

                progress_bar.progress(1.0, text=collect_res.message)
                status_box.update(
                    label=collect_res.message,
                    state="complete" if collect_res.status in {"success", "partial"} else "error",
                )
            st.session_state["last_collection_result"] = collect_res
            st.rerun()

    if not is_logged_in:
        st.warning(
            "This candidate is not logged in to Naukri yet. Complete login first so job "
            "discovery and tracking only run against the authenticated candidate profile.",
            title="Naukri login required",
        )

    if collect_res := st.session_state.get("last_collection_result"):
        if collect_res.status == "success":
            st.success(collect_res.message)
        elif collect_res.status == "partial":
            st.warning(collect_res.message, title="Partial collection")
        elif collect_res.status == "challenge":
            st.warning(collect_res.message, title="Verification challenge")
        else:
            st.error(collect_res.message)

    if parsed_resume is not None:
        rescore_sig = (
            candidate.id,
            parsed_resume.raw_text_hash,
            parsed_resume.experience_years,
            tuple(candidate.preferences.target_roles),
            candidate.preferences.max_experience_years,
            candidate.preferences.min_match_score,
        )
        saved_jobs = repo.list_jobs(candidate.id)
        needs_rescore = bool(saved_jobs) and (
            st.session_state.get("jobs_rescore_sig") != rescore_sig
            or any(is_legacy_breakdown(j.score_breakdown_json) for j in saved_jobs)
        )
        if needs_rescore:
            repo.rescore_candidate_jobs(candidate, parsed_resume)
        st.session_state["jobs_rescore_sig"] = rescore_sig

    all_candidate_jobs = repo.list_jobs(
        candidate.id,
        min_score_exclusive=candidate.preferences.min_match_score,
    )

    available_locations = extract_location_options(all_candidate_jobs)
    available_companies = sorted({j.company for j in all_candidate_jobs if j.company})

    # Search & filters bar
    with st.container(border=True):
        row1 = st.columns(2)
        with row1[0]:
            search_text = st.text_input(
                "Search title, company, or skills",
                type="search",
                live="300ms",
                placeholder="e.g. FastAPI, CloudScale, Java AWS (comma = OR)...",
                key="job_search_text",
            )
        with row1[1]:
            role_keyword = st.text_input(
                "Role / title keyword",
                live="300ms",
                placeholder=(
                    f"e.g. {', '.join(candidate.preferences.target_roles[:2])} (comma = OR)"
                ),
                key="job_role_keyword",
            )

        row2 = st.columns([3, 2], vertical_alignment="center")
        with row2[0]:
            selected_apply_types = st.pills(
                "Application type",
                options=["direct", "bot", "external", "unknown"],
                default=["direct", "bot", "external", "unknown"],
                selection_mode="multi",
                wrap=True,
                format_func=lambda k: APPLY_TYPE_LABELS[k],
                key="job_apply_types",
            )
        with row2[1]:
            posted_within = st.segmented_control(
                "Posted within",
                options=["All", "24h", "3d", "7d", "30d"],
                default="All",
                key="job_posted_within",
            ) or "All"

        row3 = st.columns([2, 2, 2])
        with row3[0]:
            score_low, score_high = st.slider(
                "Match score %",
                min_value=40.0,
                max_value=100.0,
                value=(40.0, 100.0),
                step=1.0,
                key="job_score_range",
            )
        with row3[1]:
            selected_locations = st.multiselect(
                "Location",
                options=available_locations,
                key="job_locations",
            )
        with row3[2]:
            selected_companies = st.multiselect(
                "Company",
                options=available_companies,
                key="job_companies",
            )

    criteria = JobFilterCriteria(
        search_text=search_text or "",
        role_keyword=role_keyword or "",
        apply_types=list(selected_apply_types),
        score_min=float(score_low),
        score_max=float(score_high),
        posted_within=posted_within,  # type: ignore[arg-type]
        locations=list(selected_locations),
        companies=list(selected_companies),
    )

    filtered_jobs = filter_jobs(
        all_candidate_jobs,
        criteria,
        min_threshold_exclusive=candidate.preferences.min_match_score,
    )
    has_active_filters = bool(
        criteria.search_text.strip()
        or criteria.role_keyword.strip()
        or len(criteria.apply_types) < 4
        or criteria.score_min > 40.0
        or criteria.score_max < 100.0
        or criteria.posted_within != "All"
        or criteria.locations
        or criteria.companies
    )

    summary_cols = st.columns([4, 1], vertical_alignment="center")
    with summary_cols[0]:
        st.caption(
            f"Showing **{len(filtered_jobs)}** of **{len(all_candidate_jobs)}** matched jobs."
        )
    with summary_cols[1]:
        if has_active_filters and st.button(
            "Reset filters",
            icon=":material/filter_alt_off:",
            key="btn_reset_job_filters",
            width="stretch",
        ):
            for filter_key in (
                "job_search_text",
                "job_role_keyword",
                "job_apply_types",
                "job_score_range",
                "job_posted_within",
                "job_locations",
                "job_companies",
            ):
                st.session_state.pop(filter_key, None)
            st.rerun()

    if all_candidate_jobs and not filtered_jobs:
        reasons = summarize_filter_drop_reasons(
            all_candidate_jobs,
            criteria,
            min_threshold_exclusive=candidate.preferences.min_match_score,
        )
        st.warning(
            f"{len(all_candidate_jobs)} matched job(s) are saved for this candidate, "
            "but 0 match all current filters: " + " · ".join(reasons),
            title="All matched jobs hidden by active filters",
        )

    grouped = split_jobs_by_apply_type(filtered_jobs)

    tab_direct, tab_bot, tab_external, tab_unknown = st.tabs(
        [
            f"Direct Apply ({len(grouped['direct'])})",
            f"Apply via Bot ({len(grouped['bot'])})",
            f"External Site ({len(grouped['external'])})",
            f"Unknown ({len(grouped['unknown'])})",
        ],
        on_change="rerun",
    )

    with tab_direct:
        _render_job_table(grouped["direct"], "direct")
    with tab_bot:
        _render_job_table(grouped["bot"], "bot")
    with tab_external:
        _render_job_table(grouped["external"], "external")
    with tab_unknown:
        _render_job_table(grouped["unknown"], "unknown")

    # Single-job score breakdown inspector & manual "Mark as applied" action
    if filtered_jobs:
        with st.container(border=True):
            st.subheader("Job score breakdown & manual apply tracking")
            jobs_by_id = {job.id: job for job in filtered_jobs}
            insp_cols = st.columns([3, 1], vertical_alignment="bottom")
            with insp_cols[0]:
                selected_job_id = st.selectbox(
                    "Select a job to inspect breakdown or record manual application",
                    options=[job.id for job in filtered_jobs],
                    format_func=lambda jid: (
                        f"{jobs_by_id[jid].company} — {jobs_by_id[jid].title} "
                        f"({jobs_by_id[jid].match_score:.1f}% · "
                        f"{APPLY_TYPE_LABELS.get(jobs_by_id[jid].apply_type, 'Unknown')})"
                    ),
                    key="selected_job_inspect_id",
                )
            chosen_job = jobs_by_id[selected_job_id]
            bd = chosen_job.score_breakdown_json or {}
            with insp_cols[1]:
                already_applied = repo.get_application_by_source_id(
                    candidate.id,
                    chosen_job.source_job_id,
                )
                if already_applied is not None:
                    st.button(
                        f"Recorded ({already_applied.status})",
                        disabled=True,
                        key="btn_already_applied",
                        width="stretch",
                    )
                else:
                    if st.button(
                        "Mark as applied",
                        icon=":material/check:",
                        key="btn_mark_as_applied",
                        width="stretch",
                    ):
                        fu_days = int(
                            st.session_state.get(
                                "active_follow_up_days",
                                DEFAULT_FOLLOW_UP_DAYS,
                            )
                        )
                        mark_job_as_applied(
                            repo,
                            candidate.id,
                            chosen_job,
                            follow_up_days=fu_days,
                        )
                        st.toast(
                            f"Recorded manual application for {chosen_job.company} — "
                            f"{chosen_job.title}."
                        )
                        st.rerun()

            st.caption(
                f"Breakdown tooltip: {format_score_breakdown(bd)}"
            )

    _render_export_panel(candidate, filtered_jobs, settings)

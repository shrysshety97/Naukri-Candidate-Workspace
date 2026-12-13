"""Section 1: Candidate card, KPI metrics, follow-up reminders, and application tracker."""

from __future__ import annotations

from datetime import UTC, datetime

import pandas as pd
import streamlit as st

from naukri_workspace.config import CandidateConfig, ensure_candidate_dirs
from naukri_workspace.db import WorkspaceRepository
from naukri_workspace.naukri import CandidateBrowserManager, sync_applied_jobs
from naukri_workspace.resume import ParsedResume
from naukri_workspace.settings import AppSettings
from naukri_workspace.tracker import (
    APPLICATION_STATUSES,
    compute_tracker_metrics,
    get_due_and_overdue_reminders,
    mark_follow_up_completed,
    snooze_follow_up,
    update_application_status_manual,
)


def _render_candidate_card(
    candidate: CandidateConfig,
    repo: WorkspaceRepository,
) -> None:
    cand_state = repo.get_candidate_state(candidate.id)
    parsed: ParsedResume | None = st.session_state.get("candidate_parsed_resume")
    masked_user = (
        st.session_state.get("candidate_masked_username")
        or (cand_state.masked_username if cand_state else "***")
    )
    login_status = cand_state.login_status if cand_state else "unknown"

    status_badge_map = {
        "logged_in": ":green[Logged in]",
        "session_expired": ":orange[Session expired]",
        "challenge": ":red[Challenge required]",
        "blocked": ":red[Blocked (backoff)]",
        "error": ":red[Error]",
        "unknown": ":gray[Unknown]",
    }

    with st.container(border=True):
        top_cols = st.columns([3, 1])
        with top_cols[0]:
            st.subheader(candidate.display_name)
            st.caption(
                f"ID: `{candidate.id}` · Account: `{masked_user}` · "
                f"Target roles: {', '.join(candidate.preferences.target_roles)} · "
                f"Locations: {', '.join(candidate.preferences.locations) or 'Any'}"
            )
        with top_cols[1]:
            st.markdown(f"**Login status**  \n{status_badge_map.get(login_status, login_status)}")

        info_cols = st.columns(3)
        with info_cols[0]:
            if parsed is not None:
                parsed_str = parsed.parsed_at.strftime("%Y-%m-%d %H:%M UTC")
                cache_note = " (cached)" if st.session_state.get("candidate_resume_cached") else ""
                st.markdown(f"**Resume**: `{parsed.file_name}`{cache_note}")
                st.caption(f"Last parsed: {parsed_str}")
            else:
                st.markdown("**Resume**: Not parsed")
        with info_cols[1]:
            exp_val = parsed.experience_years if parsed else 0.0
            titles_str = ", ".join(parsed.titles) if (parsed and parsed.titles) else "—"
            st.markdown(
                f"**Experience**: {exp_val:.1f} yrs "
                f"(max req ≤ {candidate.preferences.max_experience_years:g} yrs)"
            )
            st.caption(f"Titles: {titles_str}")
        with info_cols[2]:
            edu_str = "; ".join(parsed.education[:2]) if (parsed and parsed.education) else "—"
            st.markdown("**Education**")
            st.caption(edu_str)

        if parsed and parsed.skills:
            st.markdown("**Extracted skills:** " + ", ".join(f"`{s}`" for s in parsed.skills))


def _render_follow_ups_panel(
    candidate: CandidateConfig,
    repo: WorkspaceRepository,
) -> None:
    reminders = get_due_and_overdue_reminders(repo, candidate.id)
    with st.container(border=True):
        st.markdown("**Follow-ups due**")
        if not reminders:
            st.caption("No overdue or upcoming follow-up reminders.")
            return

        for rem in reminders:
            row_cols = st.columns([4, 2, 1, 1], vertical_alignment="center")
            with row_cols[0]:
                if rem.urgency == "overdue":
                    st.error(
                        f"**OVERDUE ({rem.days_overdue}d)** — {rem.company}: {rem.role} "
                        f"(due {rem.due_date.isoformat()})",
                        icon=":material/warning:",
                    )
                elif rem.urgency == "due_today":
                    st.warning(
                        f"**DUE TODAY** — {rem.company}: {rem.role} "
                        f"(due {rem.due_date.isoformat()})",
                        icon=":material/schedule:",
                    )
                else:
                    st.info(
                        f"Upcoming — {rem.company}: {rem.role} (due {rem.due_date.isoformat()})",
                        icon=":material/event:",
                    )
            with row_cols[1]:
                st.caption(f"Status: `{rem.application_status}`")
            with row_cols[2]:
                if st.button(
                    "Done",
                    key=f"fu_done_{candidate.id}_{rem.follow_up_id}",
                    width="stretch",
                ):
                    mark_follow_up_completed(repo, candidate.id, rem.follow_up_id)
                    st.rerun()
            with row_cols[3]:
                if st.button(
                    "Snooze +3d",
                    key=f"fu_snooze_{candidate.id}_{rem.follow_up_id}",
                    width="stretch",
                ):
                    snooze_follow_up(repo, candidate.id, rem.follow_up_id, snooze_days=3)
                    st.rerun()


def render_section_tracker(
    candidate: CandidateConfig,
    settings: AppSettings,
    repo: WorkspaceRepository,
    browser_manager: CandidateBrowserManager,
) -> None:
    """Render Section 1: Candidate summary, KPI metrics, follow-ups, and application tracker."""
    st.header("1. Candidate information and application tracker")

    _render_candidate_card(candidate, repo)

    metrics = compute_tracker_metrics(repo, candidate.id)
    metric_cols = st.columns(5)
    metric_cols[0].metric("Applied", metrics.applied, border=True)
    metric_cols[1].metric("Viewed", metrics.viewed, border=True)
    metric_cols[2].metric("Shortlisted", metrics.shortlisted, border=True)
    metric_cols[3].metric("Rejected", metrics.rejected, border=True)
    metric_cols[4].metric(
        "Follow-ups due",
        metrics.follow_ups_due,
        delta=f"{metrics.overdue_count} overdue" if metrics.overdue_count > 0 else None,
        delta_color="inverse" if metrics.overdue_count > 0 else "off",
        border=True,
    )

    _render_follow_ups_panel(candidate, repo)

    with st.container(border=True):
        cand_state = repo.get_candidate_state(candidate.id)
        is_logged_in = cand_state is not None and cand_state.login_status == "logged_in"

        action_cols = st.columns([3, 1, 1], vertical_alignment="bottom")
        with action_cols[0]:
            st.subheader("Application tracker")
        with action_cols[1]:
            follow_up_days = st.number_input(
                "Default follow-up (days)",
                min_value=1,
                max_value=60,
                value=settings.follow_up_days,
                key=f"follow_up_days_{candidate.id}",
            )
            st.session_state["active_follow_up_days"] = int(follow_up_days)
        with action_cols[2]:
            if st.button(
                "Sync status",
                icon=":material/sync:",
                key="btn_sync_status",
                disabled=not is_logged_in,
                width="stretch",
            ):
                paths = ensure_candidate_dirs(candidate, settings.project_root)
                sync_res = sync_applied_jobs(
                    browser_manager,
                    candidate,
                    paths,
                    repo,
                    base_url=settings.naukri_base_url,
                    follow_up_days=int(follow_up_days),
                    headless=settings.playwright_headless,
                    backoff_cycles=settings.block_backoff_cycles,
                )
                st.session_state["last_sync_result"] = sync_res
                st.rerun()

        if not is_logged_in:
            st.caption("Log in to this candidate's Naukri profile to enable Applied Jobs sync.")

        if sync_res := st.session_state.get("last_sync_result"):
            if sync_res.status == "success":
                st.success(sync_res.message)
            elif sync_res.status == "challenge":
                st.warning(sync_res.message, title="Challenge detected")
            else:
                st.error(sync_res.message)

        apps = repo.list_applications(candidate.id)
        if not apps:
            st.info(
                "No applications recorded yet for this candidate. "
                "Use Section 2 to click 'Mark as applied' after applying manually on Naukri, "
                "or click 'Sync status' to pull Applied Jobs from Naukri."
            )
        else:
            app_rows = []
            for app in apps:
                app_rows.append(
                    {
                        "id": app.id,
                        "Company": app.company,
                        "Role": app.role,
                        "Job Link": app.job_url,
                        "Applied Date/Time": app.applied_at.strftime("%Y-%m-%d %H:%M"),
                        "Status": app.status,
                        "Last Status Check": (
                            app.last_status_check_at.strftime("%Y-%m-%d %H:%M")
                            if app.last_status_check_at
                            else "—"
                        ),
                        "Follow-up Date": app.follow_up_date,
                        "Notes": app.notes,
                    }
                )
            df_apps = pd.DataFrame(app_rows)
            edited_df = st.data_editor(
                df_apps,
                key="tracker_status_editor",
                hide_index=True,
                alt="Candidate application tracker table",
                disabled=[
                    "id",
                    "Company",
                    "Role",
                    "Job Link",
                    "Applied Date/Time",
                    "Last Status Check",
                ],
                column_config={
                    "id": None,
                    "Job Link": st.column_config.LinkColumn("Job Link", display_text="Open"),
                    "Status": st.column_config.SelectboxColumn(
                        "Status",
                        options=list(APPLICATION_STATUSES),
                        required=True,
                    ),
                    "Follow-up Date": st.column_config.DateColumn("Follow-up Date"),
                },
                width="stretch",
            )

            if st.button(
                "Save status edits",
                icon=":material/save:",
                key="btn_save_tracker_edits",
            ):
                changes = 0
                apps_by_id = {a.id: a for a in apps}
                for _, row in edited_df.iterrows():
                    app_id = int(row["id"])
                    orig = apps_by_id[app_id]
                    new_status = str(row["Status"])
                    raw_fu = row["Follow-up Date"]
                    new_fu = (
                        raw_fu.date()
                        if isinstance(raw_fu, (pd.Timestamp, datetime))
                        else raw_fu
                    )
                    if pd.isna(new_fu):
                        new_fu = None
                    new_notes = str(row["Notes"] or "")
                    if (
                        new_status != orig.status
                        or new_fu != orig.follow_up_date
                        or new_notes != (orig.notes or "")
                    ):
                        update_application_status_manual(
                            repo,
                            candidate.id,
                            app_id,
                            new_status=new_status,
                            follow_up_date=new_fu,
                            notes=new_notes,
                        )
                        changes += 1
                if changes:
                    st.toast(f"Saved {changes} application update(s).")
                    st.rerun()
                else:
                    st.info("No tracker edits to save.")

        with st.expander("Status history log", expanded=False):
            history = repo.list_status_history(candidate.id)
            if not history:
                st.caption("No status history recorded yet.")
            else:
                apps_map = {a.id: a for a in apps}
                hist_rows = []
                for h in history:
                    app_ref = apps_map.get(h.application_id)
                    hist_rows.append(
                        {
                            "Changed At": (
                                h.changed_at.astimezone(UTC).strftime("%Y-%m-%d %H:%M")
                                if h.changed_at.tzinfo
                                else h.changed_at.strftime("%Y-%m-%d %H:%M")
                            ),
                            "Company": app_ref.company if app_ref else "—",
                            "Role": app_ref.role if app_ref else f"App #{h.application_id}",
                            "From": h.old_status or "—",
                            "To": h.new_status,
                            "Source": h.source,
                            "Note": h.note,
                        }
                    )
                st.dataframe(
                    pd.DataFrame(hist_rows),
                    hide_index=True,
                    alt="Application status change history",
                    width="stretch",
                )

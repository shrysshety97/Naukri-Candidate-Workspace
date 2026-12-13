"""Centralized Streamlit session state initialization, reset, and shared resources."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import streamlit as st
from dotenv import load_dotenv

from naukri_workspace.db import (
    WorkspaceRepository,
    create_db_engine,
    create_session_factory,
    run_migrations,
)
from naukri_workspace.naukri import CandidateBrowserManager
from naukri_workspace.settings import AppSettings

# All candidate-scoped session state keys that MUST be cleared on candidate switch
CANDIDATE_SCOPED_KEYS: tuple[str, ...] = (
    "candidate_pipeline_steps",
    "candidate_auth_result",
    "candidate_creds_warning",
    "candidate_masked_username",
    "candidate_parsed_resume",
    "candidate_resume_cached",
    "candidate_paths",
    "last_collection_result",
    "last_sync_result",
    "last_export_bundle",
    "candidate_switch_error",
    "jobs_rescore_sig",
    # Filter & selection widget keys
    "job_search_text",
    "job_role_keyword",
    "job_apply_types",
    "job_score_range",
    "job_posted_within",
    "job_locations",
    "job_companies",
    "selected_job_inspect_id",
    "tracker_status_editor",
    "export_csv_view_mode",
)


def init_session_state() -> None:
    """Initialize global Streamlit session state defaults once."""
    st.session_state.setdefault("active_candidate_id", None)
    st.session_state.setdefault("candidate_pipeline_steps", [])
    st.session_state.setdefault("candidate_auth_result", None)
    st.session_state.setdefault("candidate_creds_warning", False)
    st.session_state.setdefault("candidate_masked_username", "")
    st.session_state.setdefault("candidate_parsed_resume", None)
    st.session_state.setdefault("candidate_resume_cached", False)
    st.session_state.setdefault("candidate_paths", None)
    st.session_state.setdefault("last_collection_result", None)
    st.session_state.setdefault("last_sync_result", None)
    st.session_state.setdefault("last_export_bundle", None)
    st.session_state.setdefault("candidate_switch_error", None)


def clear_candidate_session_state(state_dict: Any | None = None) -> None:
    """Remove every candidate-scoped key from session state when switching candidates."""
    target = st.session_state if state_dict is None else state_dict
    for key in CANDIDATE_SCOPED_KEYS:
        target.pop(key, None)


@st.cache_resource
def get_repository(database_url: str, project_root_str: str) -> WorkspaceRepository:
    """Run Alembic migrations once and return a candidate-isolated repository."""
    run_migrations(database_url, Path(project_root_str))
    engine = create_db_engine(database_url)
    return WorkspaceRepository(create_session_factory(engine))


@st.cache_resource
def get_browser_manager(
    headless: bool,
    delay_min_sec: float,
    delay_max_sec: float,
) -> CandidateBrowserManager:
    """Return a single sequential Playwright browser manager shared across reruns."""
    return CandidateBrowserManager(
        headless=headless,
        delay_min_sec=delay_min_sec,
        delay_max_sec=delay_max_sec,
    )


def build_runtime_settings() -> AppSettings:
    """Load fresh runtime settings and candidate env vars from project `.env`."""
    root_override = os.environ.get("PROJECT_ROOT")
    base_root = Path(root_override) if root_override else Path(__file__).resolve().parents[3]
    env_file = base_root / ".env"
    if env_file.is_file():
        load_dotenv(dotenv_path=env_file, override=False)
    return AppSettings()

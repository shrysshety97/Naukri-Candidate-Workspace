"""Streamlit entrypoint for naukri-candidate-workspace (Phase 1)."""

from __future__ import annotations

import sys
from pathlib import Path

_SRC_DIR = Path(__file__).resolve().parent / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

import streamlit as st  # noqa: E402

from naukri_workspace.logging_utils import configure_logging  # noqa: E402
from naukri_workspace.ui.section_jobs import render_section_jobs  # noqa: E402
from naukri_workspace.ui.section_tracker import render_section_tracker  # noqa: E402
from naukri_workspace.ui.sidebar import render_sidebar  # noqa: E402
from naukri_workspace.ui.state import (  # noqa: E402
    build_runtime_settings,
    get_browser_manager,
    get_repository,
    init_session_state,
)

st.set_page_config(
    page_title="Naukri Candidate Workspace",
    page_icon=":material/work:",
    layout="wide",
    initial_sidebar_state="expanded",
)

configure_logging()
init_session_state()

settings = build_runtime_settings()
repo = get_repository(settings.resolved_database_url(), str(settings.project_root))
browser_manager = get_browser_manager(
    settings.playwright_headless,
    settings.scrape_delay_min_sec,
    settings.scrape_delay_max_sec,
)

active_candidate = render_sidebar(settings, repo, browser_manager)

if active_candidate is None:
    st.title("Naukri Candidate Workspace")
    st.info(
        "Configure candidates in `config/candidates.json` (see `config/candidates.example.json`) "
        "and select an enabled candidate from the sidebar to begin.",
        title="Waiting for candidate selection",
    )
else:
    st.title(f"Workspace · {active_candidate.display_name}")
    render_section_tracker(active_candidate, settings, repo, browser_manager)
    st.divider()
    render_section_jobs(active_candidate, settings, repo, browser_manager)

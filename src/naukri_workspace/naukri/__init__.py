"""Naukri Playwright automation: selectors, browser isolation, login, collection, and sync."""

from naukri_workspace.naukri.applied_sync import (
    SyncResult,
    normalize_naukri_status,
    sync_applied_jobs,
)
from naukri_workspace.naukri.auth import (
    AuthResult,
    login_candidate,
    resume_after_manual_challenge,
)
from naukri_workspace.naukri.browser import CandidateBrowserManager
from naukri_workspace.naukri.classifier import (
    ApplyType,
    classify_apply_control_info,
    classify_html_fragment,
    classify_job_page,
)
from naukri_workspace.naukri.collector import (
    CollectionResult,
    PostedTimeInfo,
    collect_matching_jobs_for_candidate,
    extract_source_job_id,
    parse_posted_time,
)

__all__ = [
    "ApplyType",
    "AuthResult",
    "CandidateBrowserManager",
    "CollectionResult",
    "PostedTimeInfo",
    "SyncResult",
    "classify_apply_control_info",
    "classify_html_fragment",
    "classify_job_page",
    "collect_matching_jobs_for_candidate",
    "extract_source_job_id",
    "login_candidate",
    "normalize_naukri_status",
    "parse_posted_time",
    "resume_after_manual_challenge",
    "sync_applied_jobs",
]

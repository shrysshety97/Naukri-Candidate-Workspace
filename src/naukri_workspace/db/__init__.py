"""SQLAlchemy 2 database models, session factory, and candidate-isolated repository."""

from naukri_workspace.db.models import (
    Application,
    Base,
    CandidateState,
    FollowUp,
    Job,
    ResumeProfile,
    Run,
    StatusHistory,
)
from naukri_workspace.db.repository import WorkspaceRepository
from naukri_workspace.db.session import (
    create_db_engine,
    create_session_factory,
    init_db,
    run_migrations,
)

__all__ = [
    "Application",
    "Base",
    "CandidateState",
    "FollowUp",
    "Job",
    "ResumeProfile",
    "Run",
    "StatusHistory",
    "WorkspaceRepository",
    "create_db_engine",
    "create_session_factory",
    "init_db",
    "run_migrations",
]

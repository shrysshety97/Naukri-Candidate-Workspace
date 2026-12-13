"""Initial multi-candidate workspace schema.

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-03
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "candidates_state",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("candidate_id", sa.String(length=64), nullable=False),
        sa.Column("display_name", sa.String(length=200), nullable=False),
        sa.Column("masked_username", sa.String(length=200), nullable=False),
        sa.Column("login_status", sa.String(length=32), nullable=False),
        sa.Column("challenge_screenshot_path", sa.Text(), nullable=True),
        sa.Column("consecutive_blocks", sa.Integer(), nullable=False),
        sa.Column("backoff_remaining_cycles", sa.Integer(), nullable=False),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_sync_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("candidate_id"),
    )
    op.create_index("ix_candidates_state_candidate_id", "candidates_state", ["candidate_id"])

    op.create_table(
        "resume_profiles",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("candidate_id", sa.String(length=64), nullable=False),
        sa.Column("file_path", sa.Text(), nullable=False),
        sa.Column("file_name", sa.String(length=255), nullable=False),
        sa.Column("file_mtime", sa.Float(), nullable=False),
        sa.Column("raw_text", sa.Text(), nullable=False),
        sa.Column("raw_text_hash", sa.String(length=64), nullable=False),
        sa.Column("skills_json", sa.JSON(), nullable=False),
        sa.Column("education_json", sa.JSON(), nullable=False),
        sa.Column("experience_years", sa.Float(), nullable=False),
        sa.Column("titles_json", sa.JSON(), nullable=False),
        sa.Column("parsed_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("candidate_id"),
    )
    op.create_index("ix_resume_profiles_candidate_id", "resume_profiles", ["candidate_id"])

    op.create_table(
        "runs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("candidate_id", sa.String(length=64), nullable=False),
        sa.Column("run_type", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("items_processed", sa.Integer(), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("screenshot_path", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_runs_candidate_id", "runs", ["candidate_id"])

    op.create_table(
        "jobs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("candidate_id", sa.String(length=64), nullable=False),
        sa.Column("source_job_id", sa.String(length=128), nullable=False),
        sa.Column("title", sa.String(length=300), nullable=False),
        sa.Column("company", sa.String(length=255), nullable=False),
        sa.Column("location", sa.String(length=255), nullable=False),
        sa.Column("experience_text", sa.String(length=100), nullable=False),
        sa.Column("min_exp_years", sa.Float(), nullable=True),
        sa.Column("max_exp_years", sa.Float(), nullable=True),
        sa.Column("skills_json", sa.JSON(), nullable=False),
        sa.Column("description_snippet", sa.Text(), nullable=False),
        sa.Column("job_url", sa.Text(), nullable=False),
        sa.Column("apply_type", sa.String(length=32), nullable=False),
        sa.Column("match_score", sa.Float(), nullable=False),
        sa.Column("score_breakdown_json", sa.JSON(), nullable=False),
        sa.Column("posted_date", sa.String(length=64), nullable=False),
        sa.Column("posted_time_raw", sa.String(length=100), nullable=False),
        sa.Column("posted_time_approx", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_posted_time_approx", sa.Boolean(), nullable=False),
        sa.Column("run_id", sa.Integer(), nullable=True),
        sa.Column("scraped_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "candidate_id",
            "source_job_id",
            name="uq_jobs_candidate_source_job_id",
        ),
    )
    op.create_index("ix_jobs_candidate_id", "jobs", ["candidate_id"])
    op.create_index("ix_jobs_candidate_apply_type", "jobs", ["candidate_id", "apply_type"])
    op.create_index("ix_jobs_candidate_score", "jobs", ["candidate_id", "match_score"])

    op.create_table(
        "applications",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("candidate_id", sa.String(length=64), nullable=False),
        sa.Column("job_id", sa.Integer(), nullable=True),
        sa.Column("source_job_id", sa.String(length=128), nullable=False),
        sa.Column("company", sa.String(length=255), nullable=False),
        sa.Column("role", sa.String(length=300), nullable=False),
        sa.Column("job_url", sa.Text(), nullable=False),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("last_status_check_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("follow_up_date", sa.Date(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "candidate_id",
            "source_job_id",
            name="uq_applications_candidate_source_job_id",
        ),
    )
    op.create_index("ix_applications_candidate_id", "applications", ["candidate_id"])

    op.create_table(
        "status_history",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("candidate_id", sa.String(length=64), nullable=False),
        sa.Column("application_id", sa.Integer(), nullable=False),
        sa.Column("old_status", sa.String(length=32), nullable=True),
        sa.Column("new_status", sa.String(length=32), nullable=False),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["application_id"], ["applications.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_status_history_candidate_id", "status_history", ["candidate_id"])
    op.create_index("ix_status_history_application_id", "status_history", ["application_id"])

    op.create_table(
        "follow_ups",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("candidate_id", sa.String(length=64), nullable=False),
        sa.Column("application_id", sa.Integer(), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["application_id"], ["applications.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_follow_ups_candidate_id", "follow_ups", ["candidate_id"])
    op.create_index("ix_follow_ups_application_id", "follow_ups", ["application_id"])


def downgrade() -> None:
    op.drop_index("ix_follow_ups_application_id", table_name="follow_ups")
    op.drop_index("ix_follow_ups_candidate_id", table_name="follow_ups")
    op.drop_table("follow_ups")

    op.drop_index("ix_status_history_application_id", table_name="status_history")
    op.drop_index("ix_status_history_candidate_id", table_name="status_history")
    op.drop_table("status_history")

    op.drop_index("ix_applications_candidate_id", table_name="applications")
    op.drop_table("applications")

    op.drop_index("ix_jobs_candidate_score", table_name="jobs")
    op.drop_index("ix_jobs_candidate_apply_type", table_name="jobs")
    op.drop_index("ix_jobs_candidate_id", table_name="jobs")
    op.drop_table("jobs")

    op.drop_index("ix_runs_candidate_id", table_name="runs")
    op.drop_table("runs")

    op.drop_index("ix_resume_profiles_candidate_id", table_name="resume_profiles")
    op.drop_table("resume_profiles")

    op.drop_index("ix_candidates_state_candidate_id", table_name="candidates_state")
    op.drop_table("candidates_state")

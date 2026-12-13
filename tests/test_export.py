"""Tests for 3-sheet Excel workbook export, hyperlinks, filters, CSVs, and isolation."""

from __future__ import annotations

import io
from datetime import UTC, datetime, timedelta
from pathlib import Path

import openpyxl
import pandas as pd
import pytest

from naukri_workspace.db.models import Job
from naukri_workspace.export import (
    EXCEL_HEADERS,
    export_combined_csv_bytes,
    export_filtered_csv_bytes,
    export_matched_jobs_workbook,
)
from naukri_workspace.ui.filtering import JobFilterCriteria, filter_jobs


def _job(
    jid: int,
    *,
    candidate_id: str = "cand_001",
    company: str = "Acme",
    title: str = "Python Developer",
    apply_type: str = "direct",
    score: float = 80.0,
    url: str = "https://naukri.example/job/1",
    location: str = "Bengaluru",
) -> Job:
    now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    return Job(
        id=jid,
        candidate_id=candidate_id,
        source_job_id=f"src_{jid}",
        title=title,
        company=company,
        location=location,
        experience_text="0-1 Yrs",
        skills_json=["Python"],
        description_snippet="Python API work",
        job_url=url,
        apply_type=apply_type,
        match_score=score,
        score_breakdown_json={"skills_overlap": 30.0},
        posted_date="2026-12-02",
        posted_time_raw="1 day ago",
        posted_time_approx=now - timedelta(days=1),
        is_posted_time_approx=True,
        scraped_at=now,
    )


def test_excel_workbook_structure_hyperlinks_sort_freeze_autofilter_and_filters(
    tmp_path: Path,
) -> None:
    jobs = [
        _job(1, company="AlphaDirect", title="Junior Python", apply_type="direct", score=72.5,
             url="https://naukri.example/1"),
        _job(2, company="BetaDirect", title="Python Lead", apply_type="direct", score=91.0,
             url="https://naukri.example/2"),
        _job(3, company="BotCorp", title="Python Bot Role", apply_type="bot", score=83.0,
             url="https://naukri.example/3"),
        _job(4, company="ExtCorp", title="Backend Ext", apply_type="external", score=79.5,
             url="https://careers.ext.example/4"),
        _job(5, company="UnkCorp", title="Mystery Role", apply_type="unknown", score=88.0,
             url="https://naukri.example/5"),
    ]

    out_path = export_matched_jobs_workbook(
        jobs,
        output_dir=tmp_path / "exports",
        candidate_id="cand_001",
    )
    assert out_path.exists()

    wb = openpyxl.load_workbook(out_path)
    assert wb.sheetnames == ["Direct Apply", "Apply via Bot", "External Site"]

    ws_direct = wb["Direct Apply"]
    headers = [ws_direct.cell(1, c).value for c in range(1, 7)]
    assert tuple(headers) == EXCEL_HEADERS
    assert ws_direct.freeze_panes == "A2"
    assert ws_direct.auto_filter.ref == "A1:F3"
    # Sorted descending by score
    assert ws_direct.cell(2, 1).value == "BetaDirect"
    assert ws_direct.cell(2, 3).value == 91.0
    assert ws_direct.cell(3, 1).value == "AlphaDirect"
    assert ws_direct.cell(3, 3).value == 72.5
    # Clickable hyperlink on Job Link column
    link_cell = ws_direct.cell(2, 6)
    assert link_cell.value == "https://naukri.example/2"
    assert link_cell.hyperlink is not None
    assert link_cell.hyperlink.target == "https://naukri.example/2"
    # Widened column widths
    assert ws_direct.column_dimensions["F"].width >= 20

    ws_bot = wb["Apply via Bot"]
    assert ws_bot.cell(2, 1).value == "BotCorp"
    assert ws_bot.cell(2, 6).hyperlink.target == "https://naukri.example/3"

    ws_ext = wb["External Site"]
    assert ws_ext.cell(2, 1).value == "ExtCorp"
    assert ws_ext.cell(2, 6).hyperlink.target == "https://careers.ext.example/4"

    # Filtered subset export respects search/filters
    filtered = filter_jobs(jobs, JobFilterCriteria(search_text="BotCorp"))
    filtered_path = export_matched_jobs_workbook(
        filtered,
        output_dir=tmp_path / "exports_filtered",
        candidate_id="cand_001",
    )
    wb_filtered = openpyxl.load_workbook(filtered_path)
    assert wb_filtered["Direct Apply"].max_row == 1
    assert wb_filtered["Apply via Bot"].max_row == 2
    assert wb_filtered["Apply via Bot"].cell(2, 1).value == "BotCorp"
    assert wb_filtered["External Site"].max_row == 1


def test_csv_exports_and_candidate_isolation(tmp_path: Path) -> None:
    jobs = [
        _job(1, candidate_id="cand_001", company="Alpha", apply_type="direct", score=80.0),
        _job(2, candidate_id="cand_001", company="Beta", apply_type="bot", score=90.0),
    ]

    filtered_csv = export_filtered_csv_bytes(
        jobs,
        candidate_id="cand_001",
        view_apply_type="direct",
    )
    df_filtered = pd.read_csv(io.BytesIO(filtered_csv))
    assert list(df_filtered["Company"]) == ["Alpha"]
    assert "Application Type" not in df_filtered.columns

    combined_csv = export_combined_csv_bytes(jobs, candidate_id="cand_001")
    df_combined = pd.read_csv(io.BytesIO(combined_csv))
    assert list(df_combined["Company"]) == ["Beta", "Alpha"]  # sorted descending
    assert list(df_combined["Application Type"]) == ["Apply via Bot", "Direct Apply"]

    # Cross-candidate data mixed into export must raise ValueError
    mixed = [jobs[0], _job(99, candidate_id="cand_002", company="OtherCandidateCo")]
    with pytest.raises(ValueError, match="isolation violation"):
        export_matched_jobs_workbook(
            mixed,
            output_dir=tmp_path / "exports",
            candidate_id="cand_001",
        )
    with pytest.raises(ValueError, match="isolation violation"):
        export_combined_csv_bytes(mixed, candidate_id="cand_001")

"""Three-sheet openpyxl Excel workbook exporter with hyperlinks, autofilter, and freeze."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from typing import overload

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from naukri_workspace.db.models import Job
from naukri_workspace.ui.filtering import format_posted_time_display

EXCEL_SHEET_DEFS: tuple[tuple[str, str], ...] = (
    ("direct", "Direct Apply"),
    ("bot", "Apply via Bot"),
    ("external", "External Site"),
)

EXCEL_HEADERS: tuple[str, ...] = (
    "Company",
    "Job Title",
    "Match Score %",
    "Posted Date",
    "Posted Time",
    "Job Link",
)


def _assert_single_candidate(jobs: Sequence[Job], candidate_id: str) -> None:
    for job in jobs:
        if job.candidate_id != candidate_id:
            raise ValueError(
                f"Export isolation violation: job {job.id} belongs to '{job.candidate_id}', "
                f"expected '{candidate_id}'."
            )


def _build_workbook(jobs: Sequence[Job], candidate_id: str) -> openpyxl.Workbook:
    _assert_single_candidate(jobs, candidate_id)

    wb = openpyxl.Workbook()
    # Remove default sheet after creating the three canonical sheets
    default_ws = wb.active

    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="1D4ED8", end_color="1D4ED8", fill_type="solid")
    header_align = Alignment(horizontal="left", vertical="center")
    data_align = Alignment(horizontal="left", vertical="center")
    score_align = Alignment(horizontal="right", vertical="center")

    for apply_key, sheet_name in EXCEL_SHEET_DEFS:
        ws = wb.create_sheet(title=sheet_name)
        ws.append(list(EXCEL_HEADERS))

        for col_idx in range(1, len(EXCEL_HEADERS) + 1):
            cell = ws.cell(row=1, column=col_idx)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = header_align
        ws.row_dimensions[1].height = 24

        sheet_jobs = sorted(
            (job for job in jobs if job.apply_type == apply_key),
            key=lambda j: (-float(j.match_score), j.id),
        )

        col_widths = [len(h) for h in EXCEL_HEADERS]

        for row_idx, job in enumerate(sheet_jobs, start=2):
            posted_time_str = format_posted_time_display(job)
            score_val = round(float(job.match_score), 2)
            row_values = [
                job.company,
                job.title,
                score_val,
                job.posted_date or "",
                posted_time_str,
                job.job_url,
            ]
            for col_idx, val in enumerate(row_values, start=1):
                cell = ws.cell(row=row_idx, column=col_idx, value=val)
                if col_idx == 3:
                    cell.number_format = "0.0"
                    cell.alignment = score_align
                elif col_idx == 6:
                    cell.hyperlink = str(val)
                    cell.style = "Hyperlink"
                    cell.alignment = data_align
                else:
                    cell.alignment = data_align

                text_len = len(f"{val:.1f}" if col_idx == 3 else str(val))
                col_widths[col_idx - 1] = max(col_widths[col_idx - 1], text_len)

        ws.freeze_panes = "A2"
        last_row = max(1, len(sheet_jobs) + 1)
        ws.auto_filter.ref = f"A1:{get_column_letter(len(EXCEL_HEADERS))}{last_row}"

        for col_idx, width in enumerate(col_widths, start=1):
            ws.column_dimensions[get_column_letter(col_idx)].width = min(max(width + 4, 14), 62)

    if default_ws is not None and default_ws.title in wb.sheetnames:
        wb.remove(default_ws)

    return wb


@overload
def export_matched_jobs_workbook(
    jobs: Sequence[Job],
    *,
    output_dir: Path,
    candidate_id: str,
    write_to_disk: bool = True,
) -> Path: ...


@overload
def export_matched_jobs_workbook(
    jobs: Sequence[Job],
    *,
    output_dir: Path,
    candidate_id: str,
    write_to_disk: bool = False,
) -> bytes: ...


def export_matched_jobs_workbook(
    jobs: Sequence[Job],
    *,
    output_dir: Path,
    candidate_id: str,
    write_to_disk: bool = True,
) -> Path | bytes:
    """Build the 3-sheet matched jobs Excel workbook for one candidate."""
    wb = _build_workbook(jobs, candidate_id)
    if not write_to_disk:
        buffer = BytesIO()
        wb.save(buffer)
        return buffer.getvalue()

    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    out_path = (output_dir / f"{candidate_id}_matched_jobs_{stamp}.xlsx").resolve()
    wb.save(out_path)
    return out_path

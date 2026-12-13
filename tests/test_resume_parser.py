"""Tests for resume discovery (newest file) and PDF/DOCX parsing."""

from __future__ import annotations

import os
import time
from pathlib import Path

import docx
import pytest

from naukri_workspace.resume import (
    ResumeNotFoundError,
    extract_experience_years,
    extract_titles,
    find_newest_resume,
    parse_resume_file,
    should_reparse,
)


def _create_simple_pdf(dest: Path, lines: list[str]) -> Path:
    """Create a minimal valid PDF containing selectable text lines for pdfplumber."""
    escaped_lines = [
        line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        for line in lines
    ]
    text_cmds = ["BT", "/F1 11 Tf", "50 760 Td"]
    for idx, line in enumerate(escaped_lines):
        if idx > 0:
            text_cmds.append("0 -16 Td")
        text_cmds.append(f"({line}) Tj")
    text_cmds.append("ET")
    stream_bytes = "\n".join(text_cmds).encode("latin-1")

    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n"
        ),
        (
            b"4 0 obj\n<< /Type /Font /Subtype /Type1 "
            b"/BaseFont /Helvetica >>\nendobj\n"
        ),
        (
            f"5 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"\nendstream\nendobj\n"
        ),
    ]

    pdf_chunks = [b"%PDF-1.4\n"]
    offsets = [0]
    for obj in objects:
        offsets.append(sum(len(c) for c in pdf_chunks))
        pdf_chunks.append(obj)

    xref_start = sum(len(c) for c in pdf_chunks)
    xref_lines = [f"xref\n0 {len(objects) + 1}\n", "0000000000 65535 f \n"]
    for off in offsets[1:]:
        xref_lines.append(f"{off:010d} 00000 n \n")
    trailer = (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_start}\n%%EOF\n"
    )
    pdf_chunks.append("".join(xref_lines).encode("ascii"))
    pdf_chunks.append(trailer.encode("ascii"))
    dest.write_bytes(b"".join(pdf_chunks))
    return dest


def _create_docx(
    dest: Path,
    paragraphs: list[str],
    table_rows: list[list[str]] | None = None,
) -> Path:
    document = docx.Document()
    for p in paragraphs:
        document.add_paragraph(p)
    if table_rows:
        table = document.add_table(rows=len(table_rows), cols=len(table_rows[0]))
        for r_idx, row in enumerate(table_rows):
            for c_idx, val in enumerate(row):
                table.cell(r_idx, c_idx).text = val
    document.save(dest)
    return dest


def test_find_newest_resume_picks_latest_and_ignores_temp_lock(tmp_path: Path) -> None:
    older_pdf = _create_simple_pdf(tmp_path / "resume_v1.pdf", ["Old resume"])
    newer_docx = _create_docx(tmp_path / "resume_v2.docx", ["Newer resume"])
    lock_file = tmp_path / "~$resume_v2.docx"
    lock_file.write_text("temp", encoding="utf-8")
    unrelated = tmp_path / "notes.txt"
    unrelated.write_text("ignored", encoding="utf-8")

    now = time.time()
    os.utime(older_pdf, (now - 300, now - 300))
    os.utime(newer_docx, (now - 10, now - 10))
    os.utime(lock_file, (now, now))
    os.utime(unrelated, (now, now))

    chosen = find_newest_resume(tmp_path)
    assert chosen == newer_docx.resolve()


def test_find_newest_resume_raises_when_missing(tmp_path: Path) -> None:
    with pytest.raises(ResumeNotFoundError):
        find_newest_resume(tmp_path)


def test_parse_pdf_resume_extracts_fields(tmp_path: Path) -> None:
    pdf_path = _create_simple_pdf(
        tmp_path / "aarav_resume.pdf",
        [
            "Aarav Sharma - Python Developer",
            "1.5 years of experience building REST API services.",
            "Skills: Python, FastAPI, PostgreSQL, SQL, Docker, Git, Pytest",
            "Education: B.Tech in Computer Science, VTU Bengaluru",
            "Experience: Backend Engineer (Jan 2025 - Dec 2025)",
        ],
    )
    parsed = parse_resume_file("cand_001", pdf_path)

    assert parsed.candidate_id == "cand_001"
    assert parsed.file_name == "aarav_resume.pdf"
    assert "Python" in parsed.skills
    assert "FastAPI" in parsed.skills
    assert "PostgreSQL" in parsed.skills
    assert "Docker" in parsed.skills
    assert any("B.Tech" in ed for ed in parsed.education)
    assert "Python Developer" in parsed.titles
    assert "Backend Engineer" in parsed.titles
    assert parsed.experience_years >= 1.0


def test_parse_docx_resume_extracts_fields_and_tables(tmp_path: Path) -> None:
    docx_path = _create_docx(
        tmp_path / "priya_resume.docx",
        [
            "Priya Nair",
            "Data Analyst",
            "Experience: 1 year experience in business intelligence and ETL.",
            "B.Sc Computer Science, Christ University",
        ],
        table_rows=[
            ["Skills:", "Python, SQL, Pandas, Power BI, Excel"],
        ],
    )
    parsed = parse_resume_file("cand_002", docx_path)
    assert parsed.candidate_id == "cand_002"
    assert "Python" in parsed.skills
    assert "SQL" in parsed.skills
    assert "Power BI" in parsed.skills
    assert "Data Analyst" in parsed.titles
    assert any("B.Sc" in ed for ed in parsed.education)
    assert parsed.experience_years == 1.0


def test_should_reparse_only_when_file_or_mtime_changes(tmp_path: Path) -> None:
    docx_path = _create_docx(tmp_path / "resume.docx", ["Python Developer"])
    parsed = parse_resume_file("cand_001", docx_path)

    assert should_reparse(parsed.file_path, parsed.file_mtime, docx_path) is False

    # Touch file mtime
    new_mtime = parsed.file_mtime + 5.0
    os.utime(docx_path, (new_mtime, new_mtime))
    assert should_reparse(parsed.file_path, parsed.file_mtime, docx_path) is True

    # Different file path
    other_path = _create_docx(tmp_path / "resume_new.docx", ["Python Developer"])
    assert should_reparse(parsed.file_path, parsed.file_mtime, other_path) is True


def test_education_date_ranges_not_counted_as_work_experience(tmp_path: Path) -> None:
    docx_path = _create_docx(
        tmp_path / "fresher_resume.docx",
        [
            "Shreyas",
            "Full Stack Developer",
            "Education",
            "Bachelor of Engineering - Information Science & Engineering (Dec 2021 - May 2025)",
            "Projects",
            "Task Tracker App (Jan 2024 - Apr 2024)",
            "Skills: Java, React, SQL, Docker, Git",
        ],
    )
    parsed = parse_resume_file("cand_fresher", docx_path)
    assert parsed.experience_years == 0.0


def test_extracts_nul_byte_plus_experience_numeric_dates_and_senior_titles() -> None:
    corrupted_text = (
        "Senior DevOps Engineer with 6\x00 years of experience in AWS and Kubernetes.\n"
        "EXPERIENCE\n"
        "Sr DevOps Engineer\n"
        "Acme Tech 2020 - Present\n"
        "EDUCATION\n"
        "B.E. Computer Science 2016 - 2020\n"
    )
    assert extract_experience_years(corrupted_text) >= 6.0
    titles = extract_titles(corrupted_text)
    assert "Senior DevOps Engineer" in titles

    numeric_text = (
        "Cloud Platform Engineer\n"
        "EXPERIENCE\n"
        "Walmart 08/2021 - Present\n"
    )
    assert extract_experience_years(numeric_text) >= 5.0
    assert "Cloud Platform Engineer" in extract_titles(numeric_text)

"""Typed data model for a candidate's parsed resume profile."""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import BaseModel, Field


class ParsedResume(BaseModel):
    """Structured resume summary extracted from PDF or DOCX."""

    candidate_id: str
    file_path: str
    file_name: str
    file_mtime: float
    raw_text: str
    raw_text_hash: str
    skills: list[str] = Field(default_factory=list)
    education: list[str] = Field(default_factory=list)
    experience_years: float = 0.0
    titles: list[str] = Field(default_factory=list)
    parsed_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

"""Resume discovery (newest PDF/DOCX) and structured extraction."""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime
from pathlib import Path

import docx
import pdfplumber

from naukri_workspace.resume.models import ParsedResume

SUPPORTED_RESUME_EXTENSIONS = {".pdf", ".docx"}

# Canonical tech & analytics skill catalog (canonical display -> regex patterns)
_CANONICAL_SKILLS: list[tuple[str, str]] = [
    ("Python", r"(?<![A-Za-z0-9_])python(?![A-Za-z0-9_])"),
    ("Java", r"(?<![A-Za-z0-9_])java(?![A-Za-z0-9_])"),
    ("JavaScript", r"(?<![A-Za-z0-9_])javascript(?![A-Za-z0-9_])"),
    ("TypeScript", r"(?<![A-Za-z0-9_])typescript(?![A-Za-z0-9_])"),
    ("C++", r"(?<![A-Za-z0-9_])c\+\+(?![A-Za-z0-9_])"),
    ("C#", r"(?<![A-Za-z0-9_])c#(?![A-Za-z0-9_])"),
    ("Go", r"(?<![A-Za-z0-9_])(?:Golang|Go)(?![A-Za-z0-9_])"),
    ("SQL", r"(?<![A-Za-z0-9_])sql(?![A-Za-z0-9_])"),
    ("PostgreSQL", r"(?<![A-Za-z0-9_])postgres(?:ql)?(?![A-Za-z0-9_])"),
    ("MySQL", r"(?<![A-Za-z0-9_])mysql(?![A-Za-z0-9_])"),
    ("SQLite", r"(?<![A-Za-z0-9_])sqlite(?![A-Za-z0-9_])"),
    ("MongoDB", r"(?<![A-Za-z0-9_])mongodb(?![A-Za-z0-9_])"),
    ("Redis", r"(?<![A-Za-z0-9_])redis(?![A-Za-z0-9_])"),
    ("Django", r"(?<![A-Za-z0-9_])django(?![A-Za-z0-9_])"),
    ("Flask", r"(?<![A-Za-z0-9_])flask(?![A-Za-z0-9_])"),
    ("FastAPI", r"(?<![A-Za-z0-9_])fastapi(?![A-Za-z0-9_])"),
    ("SQLAlchemy", r"(?<![A-Za-z0-9_])sqlalchemy(?![A-Za-z0-9_])"),
    ("Streamlit", r"(?<![A-Za-z0-9_])streamlit(?![A-Za-z0-9_])"),
    ("React", r"(?<![A-Za-z0-9_])react(?:\.js)?(?![A-Za-z0-9_])"),
    ("Node.js", r"(?<![A-Za-z0-9_])node(?:\.js|js)?(?![A-Za-z0-9_])"),
    ("HTML", r"(?<![A-Za-z0-9_])html5?(?![A-Za-z0-9_])"),
    ("CSS", r"(?<![A-Za-z0-9_])css3?(?![A-Za-z0-9_])"),
    ("Pandas", r"(?<![A-Za-z0-9_])pandas(?![A-Za-z0-9_])"),
    ("NumPy", r"(?<![A-Za-z0-9_])numpy(?![A-Za-z0-9_])"),
    ("Scikit-learn", r"(?<![A-Za-z0-9_])scikit-learn|sklearn(?![A-Za-z0-9_])"),
    ("TensorFlow", r"(?<![A-Za-z0-9_])tensorflow(?![A-Za-z0-9_])"),
    ("PyTorch", r"(?<![A-Za-z0-9_])pytorch(?![A-Za-z0-9_])"),
    ("Machine Learning", r"(?<![A-Za-z0-9_])machine\s+learning(?![A-Za-z0-9_])"),
    ("Deep Learning", r"(?<![A-Za-z0-9_])deep\s+learning(?![A-Za-z0-9_])"),
    ("NLP", r"(?<![A-Za-z0-9_])(?:nlp|natural\s+language\s+processing)(?![A-Za-z0-9_])"),
    ("Data Analysis", r"(?<![A-Za-z0-9_])data\s+analys(?:is|tics)(?![A-Za-z0-9_])"),
    ("Power BI", r"(?<![A-Za-z0-9_])power\s*bi(?![A-Za-z0-9_])"),
    ("Tableau", r"(?<![A-Za-z0-9_])tableau(?![A-Za-z0-9_])"),
    ("Excel", r"(?<![A-Za-z0-9_])(?:ms\s+)?excel(?![A-Za-z0-9_])"),
    ("Docker", r"(?<![A-Za-z0-9_])docker(?![A-Za-z0-9_])"),
    ("Kubernetes", r"(?<![A-Za-z0-9_])kubernetes|k8s(?![A-Za-z0-9_])"),
    ("AWS", r"(?<![A-Za-z0-9_])aws(?![A-Za-z0-9_])"),
    ("GCP", r"(?<![A-Za-z0-9_])gcp|google\s+cloud(?![A-Za-z0-9_])"),
    ("Azure", r"(?<![A-Za-z0-9_])azure(?![A-Za-z0-9_])"),
    ("Git", r"(?<![A-Za-z0-9_])git(?![A-Za-z0-9_])"),
    ("Linux", r"(?<![A-Za-z0-9_])linux(?![A-Za-z0-9_])"),
    ("REST API", r"(?<![A-Za-z0-9_])rest(?:ful)?\s*apis?(?![A-Za-z0-9_])"),
    ("GraphQL", r"(?<![A-Za-z0-9_])graphql(?![A-Za-z0-9_])"),
    ("Playwright", r"(?<![A-Za-z0-9_])playwright(?![A-Za-z0-9_])"),
    ("Selenium", r"(?<![A-Za-z0-9_])selenium(?![A-Za-z0-9_])"),
    ("Pytest", r"(?<![A-Za-z0-9_])pytest(?![A-Za-z0-9_])"),
    ("CI/CD", r"(?<![A-Za-z0-9_])ci\s*/\s*cd(?![A-Za-z0-9_])"),
    ("Apache Spark", r"(?<![A-Za-z0-9_])(?:apache\s+)?spark|pyspark(?![A-Za-z0-9_])"),
    ("Airflow", r"(?<![A-Za-z0-9_])airflow(?![A-Za-z0-9_])"),
    ("ETL", r"(?<![A-Za-z0-9_])etl(?![A-Za-z0-9_])"),
    ("Spring Boot", r"(?<![A-Za-z0-9_])spring\s+boot(?![A-Za-z0-9_])"),
    ("Statistics", r"(?<![A-Za-z0-9_])statistics(?![A-Za-z0-9_])"),
]

_COMPILED_SKILLS: list[tuple[str, re.Pattern[str]]] = [
    (
        name,
        re.compile(pattern) if name == "Go" else re.compile(pattern, re.IGNORECASE),
    )
    for name, pattern in _CANONICAL_SKILLS
]

_KNOWN_TITLES = [
    "Python Developer",
    "Backend Engineer",
    "Backend Developer",
    "Software Engineer",
    "Software Developer",
    "Associate Software Engineer",
    "Junior Software Engineer",
    "Full Stack Developer",
    "Full Stack Engineer",
    "Frontend Developer",
    "Data Analyst",
    "Junior Data Analyst",
    "Business Intelligence Analyst",
    "BI Analyst",
    "Data Scientist",
    "Data Engineer",
    "Machine Learning Engineer",
    "ML Engineer",
    "AI Engineer",
    "QA Engineer",
    "Automation Test Engineer",
    "Test Engineer",
    "DevOps Engineer",
    "Senior DevOps Engineer",
    "Sr. DevOps Engineer",
    "Sr DevOps Engineer",
    "Lead DevOps Engineer",
    "DevSecOps Engineer",
    "Cloud Engineer",
    "Senior Cloud Engineer",
    "Cloud Platform Engineer",
    "Platform Engineer",
    "Cloud Infrastructure Engineer",
    "Senior Cloud Infrastructure Engineer",
    "Site Reliability Engineer",
    "Senior Site Reliability Engineer",
    "Software Engineering Intern",
    "Data Science Intern",
]

_EDUCATION_LINE_RE = re.compile(
    r"(?i)\b(B\.?\s?Tech|B\.?\s?E\.?|M\.?\s?Tech|M\.?\s?E\.?|B\.?\s?Sc|M\.?\s?Sc|"
    r"BCA|MCA|BBA|MBA|B\.?\s?Com|Ph\.?\s?D|Bachelor(?:'s)?|Master(?:'s)?|Diploma|"
    r"University|Institute\s+of|College|School|CGPA|GPA)\b"
)

_NON_WORK_SECTION_HEADING_RE = re.compile(
    r"(?i)^\s*(?:education|academic(?:\s+background|\s+qualifications)?|"
    r"qualifications|certifications?|courses?|projects?|academic\s+projects?|"
    r"achievements?|extracurricular|publications?|skills|technical\s+skills)\s*:?\s*$"
)

_WORK_SECTION_HEADING_RE = re.compile(
    r"(?i)^\s*(?:experience|work\s+experience|professional\s+experience|"
    r"employment(?:\s+history)?|internships?|career\s+history|work\s+history)\s*:?\s*$"
)

_EXPLICIT_EXP_RE = re.compile(
    r"(?i)(\d+(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?)\s*(?:of\s+)?(?:work\s+|industry\s+)?experience"
    r"|experience\s*[:\-]\s*(\d+(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?)"
)

_MONTH_MAP = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}

_DATE_RANGE_RE = re.compile(
    r"(?i)\b([A-Za-z]{3,9})\s+(20\d{2}|19\d{2})\s*[-–—to]+\s*"
    r"(?:([A-Za-z]{3,9})\s+(20\d{2}|19\d{2})|(present|current|till\s+date))\b"
)

_NUMERIC_DATE_RANGE_RE = re.compile(
    r"(?i)\b(0?[1-9]|1[0-2])/(20\d{2}|19\d{2})\s*[-–—to]+\s*"
    r"(?:(0?[1-9]|1[0-2])/(20\d{2}|19\d{2})|(present|current|till\s+date))\b"
)

_YEAR_TO_PRESENT_RE = re.compile(
    r"(?i)\b(20\d{2}|19\d{2})\s*[-–—to]+\s*(present|current|till\s+date)\b"
)


def _normalize_extracted_text(text: str) -> str:
    """Repair PDF glyph control bytes (e.g. NUL bytes where '+' failed to decode)."""
    cleaned = re.sub(r"(?<=\d)\x00+", "+", text)
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]+", " ", cleaned)


class ResumeNotFoundError(FileNotFoundError):
    """Raised when no valid .pdf or .docx resume exists in resume_dir."""


class ResumeParseError(RuntimeError):
    """Raised when reading or parsing a resume file fails."""


def find_newest_resume(resume_dir: Path | str) -> Path:
    """Return the most recently modified .pdf or .docx resume in ``resume_dir``."""
    directory = Path(resume_dir)
    if not directory.exists() or not directory.is_dir():
        raise ResumeNotFoundError(
            f"Resume directory '{directory}' does not exist or is not a directory."
        )

    candidates = [
        item
        for item in directory.iterdir()
        if item.is_file()
        and item.suffix.lower() in SUPPORTED_RESUME_EXTENSIONS
        and not item.name.startswith("~$")
        and not item.name.startswith(".")
    ]
    if not candidates:
        raise ResumeNotFoundError(
            f"No .pdf or .docx resume files found in '{directory}'."
        )

    candidates.sort(key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
    return candidates[0].resolve()


def should_reparse(
    cached_file_path: str | None,
    cached_mtime: float | None,
    newest_path: Path,
) -> bool:
    """Determine if a candidate's resume must be re-parsed based on path and mtime."""
    if not cached_file_path or cached_mtime is None:
        return True
    try:
        resolved_cached = str(Path(cached_file_path).resolve())
    except OSError:
        resolved_cached = cached_file_path
    resolved_new = str(newest_path.resolve())
    if resolved_cached != resolved_new:
        return True
    current_mtime = newest_path.stat().st_mtime
    return abs(current_mtime - cached_mtime) > 1e-6


def extract_text_from_pdf(path: Path) -> str:
    """Extract readable text from all pages of a PDF resume using pdfplumber."""
    try:
        chunks: list[str] = []
        with pdfplumber.open(path) as pdf:
            for page in pdf.pages:
                text = _normalize_extracted_text(page.extract_text() or "")
                if text.strip():
                    chunks.append(text.strip())
        return "\n".join(chunks).strip()
    except Exception as exc:
        raise ResumeParseError(f"Failed to parse PDF resume '{path}': {exc}") from exc


def extract_text_from_docx(path: Path) -> str:
    """Extract readable text from paragraphs and tables in a DOCX resume."""
    try:
        document = docx.Document(path)
        parts: list[str] = []
        for para in document.paragraphs:
            text = para.text.strip()
            if text:
                parts.append(text)
        for table in document.tables:
            for row in table.rows:
                row_cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
                if row_cells:
                    parts.append(" | ".join(row_cells))
        return "\n".join(parts).strip()
    except Exception as exc:
        raise ResumeParseError(f"Failed to parse DOCX resume '{path}': {exc}") from exc


def extract_skills(text: str) -> list[str]:
    """Extract normalized technical and domain skills from resume text."""
    found: list[str] = []
    seen_lower: set[str] = set()

    for canonical_name, pattern in _COMPILED_SKILLS:
        if pattern.search(text):
            key = canonical_name.casefold()
            if key not in seen_lower:
                seen_lower.add(key)
                found.append(canonical_name)

    # Also capture explicitly listed skills in "Skills:" lines not in canonical list
    skills_section_re = re.compile(
        r"(?im)^(?:technical\s+)?skills\s*[:\-]\s*(.+)$"
    )
    for match in skills_section_re.finditer(text):
        raw_line = match.group(1)
        for token in re.split(r"[,|•/;]+", raw_line):
            cleaned = token.strip(" .-:\t")
            if (
                2 <= len(cleaned) <= 32
                and len(cleaned.split()) <= 3
                and cleaned.casefold() not in seen_lower
            ):
                seen_lower.add(cleaned.casefold())
                found.append(cleaned)

    return found


def extract_education(text: str) -> list[str]:
    """Extract education degree lines from resume text."""
    results: list[str] = []
    seen: set[str] = set()
    for raw_line in text.splitlines():
        line = re.sub(r"\s+", " ", raw_line).strip(" •-\t")
        if not line or len(line) > 160:
            continue
        if _EDUCATION_LINE_RE.search(line):
            key = line.casefold()
            if key not in seen:
                seen.add(key)
                results.append(line)
    return results[:6]


def extract_experience_years(text: str) -> float:
    """Estimate total professional experience in years from explicit text or work date ranges.

    Excludes date ranges inside Education / Projects / Certifications sections so
    college degree spans (e.g. 'Dec 2021 - May 2025') are never counted as work history.
    """
    normalized_text = _normalize_extracted_text(text)
    explicit_values: list[float] = []
    for match in _EXPLICIT_EXP_RE.finditer(normalized_text):
        val_str = match.group(1) or match.group(2)
        if val_str:
            explicit_values.append(float(val_str))

    # Filter lines to exclude non-work sections (Education, Projects, Certifications)
    work_lines: list[str] = []
    in_non_work_section = False
    for raw_line in normalized_text.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        if _WORK_SECTION_HEADING_RE.match(stripped):
            in_non_work_section = False
            work_lines.append(stripped)
            continue
        if _NON_WORK_SECTION_HEADING_RE.match(stripped):
            in_non_work_section = True
            continue
        if in_non_work_section:
            continue
        if _EDUCATION_LINE_RE.search(stripped):
            continue
        work_lines.append(stripped)

    work_text = "\n".join(work_lines)

    now = datetime.now(UTC)
    now_idx = now.year * 12 + (now.month - 1)
    intervals: list[tuple[int, int]] = []
    for match in _DATE_RANGE_RE.finditer(work_text):
        start_month_name, start_year_str, end_month_name, end_year_str, present = match.groups()
        start_month = _MONTH_MAP.get(start_month_name.lower())
        if not start_month:
            continue
        start_idx = int(start_year_str) * 12 + (start_month - 1)
        if present:
            end_idx = now_idx
        else:
            end_month = _MONTH_MAP.get((end_month_name or "").lower())
            if not end_month or not end_year_str:
                continue
            end_idx = int(end_year_str) * 12 + (end_month - 1)
        if end_idx >= start_idx:
            intervals.append((start_idx, end_idx + 1))

    for match in _NUMERIC_DATE_RANGE_RE.finditer(work_text):
        start_m_str, start_y_str, end_m_str, end_y_str, present = match.groups()
        start_idx = int(start_y_str) * 12 + (int(start_m_str) - 1)
        if present:
            end_idx = now_idx
        else:
            if not end_m_str or not end_y_str:
                continue
            end_idx = int(end_y_str) * 12 + (int(end_m_str) - 1)
        if end_idx >= start_idx:
            intervals.append((start_idx, end_idx + 1))

    # Strip already-matched Month/MM YYYY spans so 'Jul 2021 - Present' isn't matched again
    residual_work = _NUMERIC_DATE_RANGE_RE.sub(" ", _DATE_RANGE_RE.sub(" ", work_text))
    for match in _YEAR_TO_PRESENT_RE.finditer(residual_work):
        start_year = int(match.group(1))
        start_idx = start_year * 12 + 6  # mid-year conservative estimate when month omitted
        if now_idx >= start_idx:
            intervals.append((start_idx, now_idx + 1))

    range_years = 0.0
    if intervals:
        intervals.sort()
        merged: list[tuple[int, int]] = [intervals[0]]
        for s, e in intervals[1:]:
            prev_s, prev_e = merged[-1]
            if s <= prev_e:
                merged[-1] = (prev_s, max(prev_e, e))
            else:
                merged.append((s, e))
        total_months = sum(e - s for s, e in merged)
        range_years = round(total_months / 12.0, 1)

    if explicit_values and range_years > 0:
        return round(max(max(explicit_values), range_years), 1)
    if explicit_values:
        return round(max(explicit_values), 1)
    if range_years > 0:
        return range_years
    return 0.0


def extract_titles(text: str) -> list[str]:
    """Extract probable job titles from resume text."""
    found: list[str] = []
    seen: set[str] = set()
    for title in _KNOWN_TITLES:
        pattern = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(title)}(?![A-Za-z0-9_])", re.I)
        if pattern.search(text):
            key = title.casefold()
            if key not in seen:
                seen.add(key)
                found.append(title)
    return found[:8]


def parse_resume_file(candidate_id: str, resume_path: Path | str) -> ParsedResume:
    """Extract text and structured resume fields from a PDF or DOCX file."""
    path = Path(resume_path).resolve()
    if not path.exists() or not path.is_file():
        raise ResumeNotFoundError(f"Resume file '{path}' does not exist.")

    suffix = path.suffix.lower()
    if suffix == ".pdf":
        raw_text = extract_text_from_pdf(path)
    elif suffix == ".docx":
        raw_text = extract_text_from_docx(path)
    else:
        raise ResumeParseError(f"Unsupported resume file extension '{suffix}' for '{path}'.")

    if not raw_text:
        raise ResumeParseError(f"No readable text extracted from resume '{path}'.")

    mtime = path.stat().st_mtime
    text_hash = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()

    return ParsedResume(
        candidate_id=candidate_id,
        file_path=str(path),
        file_name=path.name,
        file_mtime=mtime,
        raw_text=raw_text,
        raw_text_hash=text_hash,
        skills=extract_skills(raw_text),
        education=extract_education(raw_text),
        experience_years=extract_experience_years(raw_text),
        titles=extract_titles(raw_text),
        parsed_at=datetime.now(UTC),
    )

# naukri-candidate-workspace (Phase 1)

Multi-candidate Streamlit workspace for managing Naukri job search across **N candidates**: automated per-candidate session login, resume parsing with modified-time caching, sequential job discovery and apply-type classification (`Direct Apply`, `Apply via Bot`, `External Site`, `Unknown`), multi-factor matching (`> 40%`), application tracking with status history and follow-up reminders, and 3-sheet Excel / CSV exports.

> [!CAUTION]
> **Terms of Service, Account-Restriction Risk, Candidate Consent & Credential Safety**
> - **Naukri Terms of Service & Restriction Risk:** Automated browsing or scraping may violate Naukri's Terms of Service and can trigger CAPTCHAs, OTP challenges, temporary rate-limiting, or account restrictions. Always use this tool conservatively.
> - **Built-in Safety Bounds (Phase 1):**
>   - **No Auto-Apply:** Phase 1 **never** clicks Apply or submits any application on Naukri. Applications are recorded only when you manually click **Mark as applied** for a single job.
>   - **Sequential & Rate-Limited:** Navigates strictly sequentially (never two candidates in parallel) with randomized 3–8 second delays, a hard cap of 50 job pages per search, and an automatic 3-cycle backoff cooldown after any rate-limit or access block.
>   - **No Anti-Bot Bypass:** If a CAPTCHA, OTP, or security challenge appears, automation stops immediately, saves a screenshot, and waits for manual completion in the opened browser window.
> - **Candidate Consent:** Only store credentials, resumes, or browser profiles for candidates who have given explicit consent for their Naukri account to be managed in this workspace.
> - **Credential Safety:** Never commit `config/candidates.json`, `.env`, `.streamlit/secrets.toml`, or `data/` (all git-ignored). Always prefer environment variables (`password_env`) over plaintext JSON `password`. Passwords and session cookies are never logged, persisted to the database, or shown in the UI.

---

## Project Layout

```text
naukri-candidate-workspace/
├── app.py                          # Streamlit dashboard entrypoint
├── alembic.ini                     # Alembic migration configuration
├── alembic/                        # Database schema migrations
├── config/
│   ├── candidates.example.json     # Committed fake configuration template
│   └── candidates.json             # Git-ignored candidate registry & credentials
├── data/                           # Git-ignored runtime storage
│   ├── app.db                      # SQLite database (or PostgreSQL via DATABASE_URL)
│   └── candidates/<candidate_id>/
│       ├── resume.pdf | .docx      # Newest file automatically selected & parsed
│       ├── browser_profile/        # Isolated Playwright persistent context
│       ├── exports/                # Generated .xlsx and .csv exports
│       └── screenshots/            # Challenge & failure screenshots
├── src/naukri_workspace/           # Application source modules
├── tests/                          # Pytest unit, fixture, and AppTest UI suite
└── scripts/                        # Demo verification & screen recording script
```

---

## Quick Start

1. **Install dependencies** (Python 3.11+):

   ```bash
   pip install -e ".[dev]"
   playwright install chromium
   ```

2. **Configure environment and candidates:**

   ```bash
   copy .env.example .env
   copy config\candidates.example.json config\candidates.json
   ```

   Edit `config/candidates.json` with each candidate's `id`, `display_name`, `resume_dir`, `naukri.username`, `naukri.password_env`, and `preferences`. Set the corresponding password environment variables in `.env` (for example `CAND_001_PWD=...`) and place each candidate's `.pdf` or `.docx` resume in `data/candidates/<candidate_id>/`.

3. **Run database migrations:**

   ```bash
   python -m alembic upgrade head
   ```

   To use PostgreSQL instead of SQLite, set `DATABASE_URL=postgresql+psycopg://user:pass@host:5432/dbname` in `.env`.

4. **Launch the workspace:**

   ```bash
   streamlit run app.py
   ```

---

## Matching & Export Rules

- **Hard Experience Filter:** Any job whose minimum required experience exceeds `preferences.max_experience_years` (e.g. `3-5 Yrs` when max is `1`) is excluded before scoring.
- **0–100 Score Breakdown (Designation & Experience Only):**
  - Job designation / role match (`70`)
  - Experience fit (`30`)
- **Threshold:** Only jobs scoring strictly greater than `preferences.min_match_score` (default `40`) are kept.
- **Excel Export:** Produces one `.xlsx` file with three sheets (`Direct Apply`, `Apply via Bot`, `External Site`), columns `Company`, `Job Title`, `Match Score %`, `Posted Date`, `Posted Time`, `Job Link` (clickable hyperlink), frozen header row, autofilter, auto-fitted widths, and descending score order. Both filtered-view CSV and combined CSV (with `Application Type`) downloads are also provided.

---

## Testing & Quality Checks

All automated tests run against local HTML fixtures and temporary databases—**never** against live Naukri.

```bash
python -m pytest -v
python -m ruff check .
```

"""Single source of truth for all Naukri DOM selectors and URL paths.

All Playwright locators and CSS/BeautifulSoup selectors used across auth,
job classification, job collection, and applied-jobs status sync MUST live here.
"""

from __future__ import annotations

import re
from urllib.parse import quote_plus

# URL paths (joined against NAUKRI_BASE_URL)
LOGIN_URL_PATH = "/nlogin/login"
HOME_URL_PATH = "/mnjuser/homepage"
APPLIED_JOBS_URL_PATH = "/myapply/historypage"


_JOB_AGE_PARAM_MAP: dict[str, str] = {
    "24h": "1",
    "3d": "3",
    "7d": "7",
    "30d": "30",
}


_REMOTE_LOCATION_KEYS: frozenset[str] = frozenset({"remote", "wfh", "work from home"})


def build_search_url(
    base_url: str,
    role: str,
    location: str = "",
    *,
    posted_within: str = "All",
    max_experience_years: float | None = None,
) -> str:
    """Build a Naukri job search URL for role, location, freshness, and experience."""
    clean_base = base_url.rstrip("/")
    slug = re.sub(r"[^a-z0-9]+", "-", role.strip().casefold()).strip("-") or "software"
    query = quote_plus(role.strip())
    clean_loc = location.strip()
    if clean_loc.casefold() in _REMOTE_LOCATION_KEYS:
        # Naukri expects wfhType=2 for Remote/WFH instead of a non-city '-jobs-in-remote' slug
        url = f"{clean_base}/{slug}-jobs?k={query}&wfhType=2"
    elif clean_loc:
        loc_slug = re.sub(r"[^a-z0-9]+", "-", clean_loc.casefold()).strip("-")
        loc_param = quote_plus(clean_loc)
        url = f"{clean_base}/{slug}-jobs-in-{loc_slug}?k={query}&l={loc_param}"
    else:
        url = f"{clean_base}/{slug}-jobs?k={query}"

    if max_experience_years is not None:
        exp_int = max(0, int(max_experience_years))
        url = f"{url}&experience={exp_int}"

    job_age = _JOB_AGE_PARAM_MAP.get(posted_within)
    if job_age:
        url = f"{url}&jobAge={job_age}&sort=f"
    return url


# Authentication & session checks
LOGGED_IN_SELECTORS: tuple[str, ...] = (
    "[data-testid='logged-in-user']",
    "[data-naukri-logged-in='true']",
    ".nI-gNb-drawer__bars",
    ".view-profile-wrapper",
    ".user-name",
    "a[href*='mnjuser/profile']",
    "a[href*='myapply/historypage']",
)

LOGIN_USERNAME_SELECTORS: tuple[str, ...] = (
    "input#usernameField",
    "input[name='username']",
    "input[placeholder*='Email ID' i]",
    "input[placeholder*='Username' i]",
    "input[type='email']",
)

LOGIN_PASSWORD_SELECTORS: tuple[str, ...] = (
    "input#passwordField",
    "input[name='password']",
    "input[type='password']",
)

LOGIN_SUBMIT_SELECTORS: tuple[str, ...] = (
    "button[data-testid='login-submit']",
    "button.loginButton",
    "button.blue-btn:has-text('Login')",
    "form button[type='submit']:has-text('Login')",
    "button[type='submit']:has-text('Login')",
    "button[type='submit']",
    "button:has-text('Login')",
)

LOGIN_ERROR_SELECTORS: tuple[str, ...] = (
    "[data-testid='login-error']",
    ".err-container",
    ".login-error",
)

# Challenge (CAPTCHA / OTP) and block/rate-limit indicators
CHALLENGE_SELECTORS: tuple[str, ...] = (
    "[data-testid='captcha-challenge']",
    "[data-testid='otp-challenge']",
    "iframe[src*='captcha' i]",
    "iframe[src*='recaptcha' i]",
    "iframe[src*='hcaptcha' i]",
    "iframe[src*='turnstile' i]",
    ".captcha-container",
    "#otp-form",
    "input[name*='otp' i]",
)

CHALLENGE_TEXT_MARKERS: tuple[str, ...] = (
    "verify you are human",
    "complete captcha",
    "security check",
    "enter otp",
    "one time password",
    "otp verification",
)

BLOCK_SELECTORS: tuple[str, ...] = (
    "[data-testid='rate-limit-block']",
    ".rate-limit-banner",
    ".access-denied",
)

BLOCK_TEXT_MARKERS: tuple[str, ...] = (
    "too many requests",
    "temporarily blocked",
    "rate limit exceeded",
    "access denied",
)

# Job search results list selectors
SEARCH_JOB_CARD_SELECTORS: tuple[str, ...] = (
    ".srp-jobtuple-wrapper",
    "article.jobTuple",
    "[data-testid='job-card']",
    ".cust-job-tuple",
)

SEARCH_CARD_TITLE_LINK_SELECTORS: tuple[str, ...] = (
    "a.title",
    "[data-testid='job-title-link']",
    "h2 a",
    "a[href*='job-listings']",
)

SEARCH_CARD_COMPANY_SELECTORS: tuple[str, ...] = (
    "a.comp-name",
    "[data-testid='job-company']",
    ".comp-name",
)

SEARCH_CARD_EXP_SELECTORS: tuple[str, ...] = (
    ".expwdth",
    "[data-testid='job-exp']",
    ".exp",
)

SEARCH_CARD_LOC_SELECTORS: tuple[str, ...] = (
    ".locWdth",
    "[data-testid='job-location']",
    ".loc",
)

SEARCH_CARD_POSTED_SELECTORS: tuple[str, ...] = (
    ".job-post-day",
    "[data-testid='job-posted']",
    ".posted-date",
)

SEARCH_CARD_SKILL_SELECTORS: tuple[str, ...] = (
    "ul.tags-gt li",
    "[data-testid='job-skills'] li",
    ".skill-tag",
)

# Job detail page selectors (read-only inspection — NEVER click apply!)
DETAIL_TITLE_SELECTORS: tuple[str, ...] = (
    "h1.styles_jd-header-title__rZwM1",
    "[data-testid='jd-title']",
    "h1",
)

DETAIL_COMPANY_SELECTORS: tuple[str, ...] = (
    ".styles_jd-header-comp-name__MvqAI a",
    ".styles_jd-header-comp-name__MvqAI",
    "[data-testid='jd-company']",
    ".jd-header-comp-name",
)

DETAIL_EXP_SELECTORS: tuple[str, ...] = (
    ".styles_jhc__exp__k_giM span",
    ".styles_jhc__exp__k_giM",
    "[data-testid='jd-experience']",
    ".exp-range",
)

DETAIL_LOC_SELECTORS: tuple[str, ...] = (
    ".styles_jhc__location__W_pVs span",
    ".styles_jhc__location__W_pVs",
    "[data-testid='jd-location']",
    ".jd-location",
)

DETAIL_POSTED_SELECTORS: tuple[str, ...] = (
    ".styles_jhc__stat__PgY67",
    "[data-testid='jd-posted']",
    ".jd-posted",
)

DETAIL_DESCRIPTION_SELECTORS: tuple[str, ...] = (
    ".styles_JDC__dang-inner-html__h0K4t",
    "[data-testid='jd-description']",
    ".job-desc",
)

DETAIL_SKILLS_SELECTORS: tuple[str, ...] = (
    ".styles_key-skill__GIPn_ a",
    "[data-testid='jd-skills'] span",
    "[data-testid='jd-skills'] a",
    ".key-skill .chip",
)

# Apply control inspection selectors (classified without ever clicking!)
APPLY_CONTROL_SELECTORS: tuple[str, ...] = (
    "[data-testid='apply-control']",
    "button#apply-button",
    "a#apply-button",
    ".styles_apply-button__uJI3A",
    "button[class*='apply' i]",
    "a[class*='apply' i]",
    "button:has-text('Apply')",
    "a:has-text('Apply')",
)

# Applied jobs history page selectors
APPLIED_ROW_SELECTORS: tuple[str, ...] = (
    "[data-testid='applied-job-row']",
    ".applied-job-card",
    "tr.applied-row",
)

APPLIED_ROW_TITLE_SELECTORS: tuple[str, ...] = (
    "[data-testid='applied-role']",
    ".applied-role",
    "a.job-link",
)

APPLIED_ROW_COMPANY_SELECTORS: tuple[str, ...] = (
    "[data-testid='applied-company']",
    ".applied-company",
)

APPLIED_ROW_STATUS_SELECTORS: tuple[str, ...] = (
    "[data-testid='applied-status']",
    ".applied-status",
)

APPLIED_ROW_DATE_SELECTORS: tuple[str, ...] = (
    "[data-testid='applied-date']",
    ".applied-date",
)

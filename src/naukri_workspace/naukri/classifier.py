"""Application-type classifier inspecting apply controls without clicking Apply."""

from __future__ import annotations

import re
from typing import Literal

from bs4 import BeautifulSoup
from playwright.sync_api import Page

from naukri_workspace.naukri import selectors

ApplyType = Literal["direct", "bot", "external", "unknown"]

_EXTERNAL_MARKERS = (
    "company site",
    "company's site",
    "company website",
    "employer site",
    "external site",
    "career site",
    "apply externally",
    "redirect",
)

_BOT_MARKERS = (
    "chatbot",
    "apply via bot",
    "apply with bot",
    "chat apply",
    "questionnaire",
    "answer questions",
    "bot",
)

_DIRECT_MARKERS = (
    "direct apply",
    "easy apply",
    "one click apply",
    "apply on naukri",
    "apply now",
    "apply",
)

_UNAVAILABLE_MARKERS = (
    "closed",
    "expired",
    "not accepting",
    "login to apply",
    "register to apply",
    "already applied",
)


def classify_apply_control_info(
    text: str,
    *,
    tag_name: str = "",
    href: str | None = None,
    css_classes: str = "",
    data_apply_type: str | None = None,
    base_host: str = "",
) -> ApplyType:
    """Classify an apply control from its read-only text, attributes, and link target."""
    if data_apply_type:
        normalized_attr = data_apply_type.strip().casefold()
        if normalized_attr in {"direct", "bot", "external", "unknown"}:
            return normalized_attr  # type: ignore[return-value]

    combined = " ".join(part for part in (text, css_classes) if part).strip().casefold()
    combined = re.sub(r"\s+", " ", combined)
    text_clean = re.sub(r"\s+", " ", (text or "").strip().casefold())

    if not combined and not href:
        return "unknown"

    if any(marker in text_clean for marker in _UNAVAILABLE_MARKERS):
        return "unknown"

    if any(marker in combined for marker in _EXTERNAL_MARKERS):
        return "external"

    if href:
        href_lower = href.strip().casefold()
        is_external_http = href_lower.startswith(("http://", "https://"))
        same_naukri = (
            "naukri.com" in href_lower
            or (base_host and base_host.casefold() in href_lower)
        )
        if is_external_http and not same_naukri:
            return "external"
        if "external" in href_lower or "company-site" in href_lower:
            return "external"

    if any(marker in combined for marker in _BOT_MARKERS):
        return "bot"

    if any(
        text_clean == marker or text_clean.startswith(f"{marker} ") or marker in text_clean
        for marker in _DIRECT_MARKERS
    ):
        # Avoid false positives on arbitrary non-apply links unless tag is button or apply class
        if text_clean in {"apply", "apply now", "direct apply", "easy apply", "one click apply"}:
            return "direct"
        if "apply" in css_classes.casefold() or tag_name.lower() == "button":
            return "direct"

    return "unknown"


def classify_job_page(page: Page, *, base_host: str = "") -> ApplyType:
    """Inspect the apply control on a Playwright job detail page without clicking it."""
    for sel in selectors.APPLY_CONTROL_SELECTORS:
        try:
            locator = page.locator(sel)
            count = locator.count()
        except Exception:
            continue

        for idx in range(min(count, 5)):
            el = locator.nth(idx)
            try:
                if not el.is_visible():
                    continue
                tag_name = el.evaluate("node => node.tagName.toLowerCase()") or ""
                text = el.inner_text(timeout=1500) or ""
                href = el.get_attribute("href")
                css_classes = el.get_attribute("class") or ""
                data_apply_type = el.get_attribute("data-apply-type")
                result = classify_apply_control_info(
                    text,
                    tag_name=tag_name,
                    href=href,
                    css_classes=css_classes,
                    data_apply_type=data_apply_type,
                    base_host=base_host,
                )
                if result != "unknown":
                    return result
            except Exception:
                continue

    return "unknown"


def classify_html_fragment(html: str, *, base_host: str = "") -> ApplyType:
    """Classify an HTML job page snippet (useful for static fixture checks)."""
    soup = BeautifulSoup(html, "lxml")
    css_only = [
        sel for sel in selectors.APPLY_CONTROL_SELECTORS if ":has-text(" not in sel
    ]
    for sel in css_only:
        for el in soup.select(sel):
            text = el.get_text(" ", strip=True)
            classes = " ".join(el.get("class") or [])
            href = el.get("href")
            data_apply = el.get("data-apply-type")
            result = classify_apply_control_info(
                text,
                tag_name=el.name or "",
                href=str(href) if href else None,
                css_classes=classes,
                data_apply_type=str(data_apply) if data_apply else None,
                base_host=base_host,
            )
            if result != "unknown":
                return result
    return "unknown"

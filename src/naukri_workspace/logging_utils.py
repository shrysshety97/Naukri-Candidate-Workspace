"""Logging utilities with username masking and secret redaction."""

from __future__ import annotations

import logging
import re
import threading

REDACTED = "***REDACTED***"

_KV_SECRET_PATTERN = re.compile(
    r"(?i)\b(password|passwd|pwd|cookie|set-cookie|authorization|token)\s*([=:])\s*([^\s,;]+)"
)


def mask_username(username: str) -> str:
    """Mask an email or login username so it can be displayed safely in UI/logs."""
    clean = username.strip()
    if not clean:
        return "***"
    if "@" in clean:
        local, domain = clean.split("@", 1)
        if len(local) <= 1:
            masked_local = "*" * 3
        elif len(local) == 2:
            masked_local = f"{local[0]}***"
        else:
            masked_local = f"{local[0]}***{local[-1]}"
        return f"{masked_local}@{domain}"
    if len(clean) <= 2:
        return f"{clean[0]}***"
    return f"{clean[:2]}***{clean[-1]}"


class SecretRegistry:
    """Thread-safe registry of runtime secrets to redact from logs."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._secrets: set[str] = set()

    def register(self, secret: str | None) -> None:
        if not secret:
            return
        if len(secret) < 2:
            return
        with self._lock:
            self._secrets.add(secret)

    def clear(self) -> None:
        with self._lock:
            self._secrets.clear()

    def redact(self, text: str) -> str:
        """Replace any registered secret or key=secret pattern inside ``text``."""
        if not text:
            return text
        result = _KV_SECRET_PATTERN.sub(rf"\1\2{REDACTED}", text)
        with self._lock:
            secrets_snapshot = sorted(self._secrets, key=len, reverse=True)
        for secret in secrets_snapshot:
            if secret in result:
                result = result.replace(secret, REDACTED)
        return result


_GLOBAL_SECRET_REGISTRY = SecretRegistry()


def register_secret(secret: str | None) -> None:
    """Register a sensitive string (such as a password or cookie) for log redaction."""
    _GLOBAL_SECRET_REGISTRY.register(secret)


def redact_text(text: str) -> str:
    """Redact registered secrets and credential key-value patterns from text."""
    return _GLOBAL_SECRET_REGISTRY.redact(text)


class SecretRedactionFilter(logging.Filter):
    """Logging filter that strips registered secrets from every emitted log record."""

    def __init__(self, registry: SecretRegistry | None = None) -> None:
        super().__init__()
        self._registry = registry or _GLOBAL_SECRET_REGISTRY

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
            record.msg = self._registry.redact(rendered)
            record.args = None
        except Exception:
            record.msg = self._registry.redact(str(record.msg))
            record.args = None
        return True


def configure_logging(level: int = logging.INFO) -> logging.Logger:
    """Configure package logging with secret redaction enabled."""
    logger = logging.getLogger("naukri_workspace")
    logger.setLevel(level)

    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setLevel(level)
        formatter = logging.Formatter(
            "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
        )
        handler.setFormatter(formatter)
        logger.addHandler(handler)

    for handler in logger.handlers:
        if not any(isinstance(f, SecretRedactionFilter) for f in handler.filters):
            handler.addFilter(SecretRedactionFilter())

    if not any(isinstance(f, SecretRedactionFilter) for f in logger.filters):
        logger.addFilter(SecretRedactionFilter())

    return logger

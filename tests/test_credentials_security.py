"""Tests for credential precedence, username masking, and log redaction."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from dotenv import dotenv_values

from naukri_workspace.config import (
    CandidateConfig,
    CredentialResolutionError,
    resolve_credentials,
)
from naukri_workspace.logging_utils import (
    REDACTED,
    SecretRedactionFilter,
    SecretRegistry,
    mask_username,
)


def _candidate(
    password: str | None = None,
    password_env: str | None = "CAND_TEST_PWD",
) -> CandidateConfig:
    naukri_block: dict[str, str] = {"username": "aarav.sharma@example.com"}
    if password is not None:
        naukri_block["password"] = password
    if password_env is not None:
        naukri_block["password_env"] = password_env
    return CandidateConfig.model_validate(
        {
            "id": "cand_test",
            "display_name": "Aarav Sharma",
            "enabled": True,
            "resume_dir": "data/candidates/cand_test/",
            "naukri": naukri_block,
            "preferences": {
                "target_roles": ["Python Developer"],
                "locations": ["Bengaluru"],
                "max_experience_years": 1,
                "min_match_score": 40,
            },
        }
    )


def test_credential_precedence_env_wins_over_json() -> None:
    cand = _candidate(password="json-fallback-secret", password_env="CAND_TEST_PWD")
    creds = resolve_credentials(cand, environ={"CAND_TEST_PWD": "env-super-secret"})
    assert creds.source == "env"
    assert creds.used_plaintext_fallback is False
    assert creds.password.get_secret_value() == "env-super-secret"
    assert creds.masked_username == "a***a@example.com"


def test_credential_fallback_to_json_flags_warning() -> None:
    cand = _candidate(password="json-fallback-secret", password_env="CAND_TEST_PWD")
    creds = resolve_credentials(cand, environ={})
    assert creds.source == "json"
    assert creds.used_plaintext_fallback is True
    assert creds.password.get_secret_value() == "json-fallback-secret"


def test_credential_error_when_neither_resolves() -> None:
    cand = _candidate(password=None, password_env="MISSING_PWD_ENV")
    with pytest.raises(CredentialResolutionError, match="MISSING_PWD_ENV"):
        resolve_credentials(cand, environ={})


def test_password_never_appears_in_repr_str_or_logs(caplog: pytest.LogCaptureFixture) -> None:
    secret = "UltraSecretPass!987"
    cand = _candidate(password=secret, password_env="CAND_TEST_PWD")
    creds = resolve_credentials(cand, environ={"CAND_TEST_PWD": secret})

    assert secret not in repr(cand)
    assert secret not in str(cand)
    assert secret not in repr(creds)
    assert secret not in str(creds)
    assert secret not in cand.model_dump_json()

    registry = SecretRegistry()
    registry.register(secret)
    logger = logging.getLogger("naukri_workspace.test_security")
    logger.setLevel(logging.INFO)
    redaction_filter = SecretRedactionFilter(registry)
    logger.addFilter(redaction_filter)
    try:
        with caplog.at_level(logging.INFO, logger="naukri_workspace.test_security"):
            logger.info("Attempting login with password=%s and raw %s", secret, secret)
            logger.info("Cookie: session_id=abc123token")
        assert secret not in caplog.text
        assert "abc123token" not in caplog.text
        assert REDACTED in caplog.text
    finally:
        logger.removeFilter(redaction_filter)


def test_username_masking() -> None:
    assert mask_username("aarav.sharma@example.com") == "a***a@example.com"
    assert mask_username("ab@example.com") == "a***@example.com"
    assert mask_username("a@example.com") == "***@example.com"
    assert mask_username("userlogin") == "us***n"


def test_dotenv_parses_plain_and_quoted_passwords(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "CAND_PLAIN=SimplePass123\nCAND_SPECIAL='Pass#With$Special!'\n",
        encoding="utf-8",
    )
    loaded = dotenv_values(env_file)
    assert loaded["CAND_PLAIN"] == "SimplePass123"
    assert loaded["CAND_SPECIAL"] == "Pass#With$Special!"

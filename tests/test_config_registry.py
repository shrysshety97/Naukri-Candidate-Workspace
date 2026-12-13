"""Tests for candidate configuration loading, validation, and scaling across N candidates."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from naukri_workspace.config import (
    ConfigValidationError,
    get_candidate_by_id,
    list_enabled_candidates,
    load_candidates_config,
)


def _make_candidate_dict(
    index: int,
    *,
    enabled: bool = True,
    display_name: str | None = None,
) -> dict:
    cid = f"cand_{index:03d}"
    return {
        "id": cid,
        "display_name": display_name or f"Candidate {index:03d}",
        "enabled": enabled,
        "resume_dir": f"data/candidates/{cid}/",
        "naukri": {
            "username": f"user{index}@example.com",
            "password_env": f"CAND_{index:03d}_PWD",
        },
        "preferences": {
            "target_roles": ["Python Developer", "Backend Engineer"],
            "locations": ["Bengaluru"],
            "max_experience_years": 1,
            "min_match_score": 40,
        },
    }


@pytest.mark.parametrize("count", [1, 5, 50])
def test_config_loads_for_n_candidates(tmp_path: Path, count: int) -> None:
    payload = {
        "candidates": [
            _make_candidate_dict(
                i,
                enabled=(i % 5 != 0) if count > 1 else True,
                display_name=f"Zed {count - i:03d}" if i % 2 == 0 else f"Alpha {i:03d}",
            )
            for i in range(1, count + 1)
        ]
    }
    cfg_path = tmp_path / "candidates.json"
    cfg_path.write_text(json.dumps(payload), encoding="utf-8")

    loaded = load_candidates_config(cfg_path)
    assert len(loaded.candidates) == count

    enabled = list_enabled_candidates(loaded)
    names = [c.display_name.casefold() for c in enabled]
    assert names == sorted(names)
    assert all(c.enabled for c in enabled)


def test_config_example_file_is_valid() -> None:
    example_path = Path(__file__).resolve().parents[1] / "config" / "candidates.example.json"
    loaded = load_candidates_config(example_path)
    assert len(loaded.candidates) == 3
    enabled = list_enabled_candidates(loaded)
    assert [c.id for c in enabled] == ["cand_001", "cand_002"]


def test_bad_configs_fail_with_clear_messages(tmp_path: Path) -> None:
    missing = tmp_path / "missing.json"
    with pytest.raises(ConfigValidationError, match="not found"):
        load_candidates_config(missing)

    malformed = tmp_path / "bad.json"
    malformed.write_text("{bad json", encoding="utf-8")
    with pytest.raises(ConfigValidationError, match="Malformed JSON"):
        load_candidates_config(malformed)

    # Duplicate IDs
    dup = tmp_path / "dup.json"
    dup.write_text(
        json.dumps({"candidates": [_make_candidate_dict(1), _make_candidate_dict(1)]}),
        encoding="utf-8",
    )
    with pytest.raises(ConfigValidationError, match="Duplicate candidate ids"):
        load_candidates_config(dup)

    # Path traversal in candidate id / resume_dir
    bad_id = _make_candidate_dict(1)
    bad_id["id"] = "../evil"
    bad_id_path = tmp_path / "bad_id.json"
    bad_id_path.write_text(json.dumps({"candidates": [bad_id]}), encoding="utf-8")
    with pytest.raises(ConfigValidationError, match="Candidate id"):
        load_candidates_config(bad_id_path)

    bad_dir = _make_candidate_dict(2)
    bad_dir["resume_dir"] = "../outside"
    bad_dir_path = tmp_path / "bad_dir.json"
    bad_dir_path.write_text(json.dumps({"candidates": [bad_dir]}), encoding="utf-8")
    with pytest.raises(ConfigValidationError, match="path traversal"):
        load_candidates_config(bad_dir_path)

    # Missing both password and password_env
    no_secret = _make_candidate_dict(3)
    del no_secret["naukri"]["password_env"]
    no_secret_path = tmp_path / "no_secret.json"
    no_secret_path.write_text(json.dumps({"candidates": [no_secret]}), encoding="utf-8")
    with pytest.raises(ConfigValidationError, match="password_env"):
        load_candidates_config(no_secret_path)

    # Empty target_roles
    no_roles = _make_candidate_dict(4)
    no_roles["preferences"]["target_roles"] = []
    no_roles_path = tmp_path / "no_roles.json"
    no_roles_path.write_text(json.dumps({"candidates": [no_roles]}), encoding="utf-8")
    with pytest.raises(ConfigValidationError, match="target_roles"):
        load_candidates_config(no_roles_path)


def test_get_candidate_by_id_raises_for_unknown(tmp_path: Path) -> None:
    cfg_path = tmp_path / "candidates.json"
    cfg_path.write_text(json.dumps({"candidates": [_make_candidate_dict(1)]}), encoding="utf-8")
    loaded = load_candidates_config(cfg_path)
    assert get_candidate_by_id(loaded, "cand_001").display_name == "Candidate 001"
    with pytest.raises(ConfigValidationError, match="Unknown candidate id"):
        get_candidate_by_id(loaded, "cand_999")

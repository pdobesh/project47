"""Tests of tools/release_json.py: the one description of agent/release.json."""

import json
from pathlib import Path

import pytest

from release_json import RELEASE_KEYS, validate

FIXTURE = Path(__file__).resolve().parents[2] / "infra-agent" / "tests" / "fixtures" / "release.json"


def good():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_the_fixture_of_infra_agent_is_a_valid_release():
    release = good()
    assert tuple(sorted(release)) == tuple(sorted(RELEASE_KEYS))
    assert validate(release) == []


@pytest.mark.parametrize("key, value, expected", [
    ("version", "1.0.0", "version has an unexpected form"),
    ("git_sha", "abc", "git_sha has an unexpected form"),
    ("zip_sha256", "F" * 64, "zip_sha256 is not a SHA-256 in hex"),
    ("zip_sha256_base64", "AAAA", "not the base64 of a SHA-256"),
    ("s3_key", "other/agent.zip", "s3_key has an unexpected form"),
    ("s3_key", "agent/../x", "s3_key has an unexpected form"),
    ("s3_version_id", "has space", "s3_version_id has an unexpected form"),
    ("prompt_hash", "a" * 63, "prompt_hash is not a SHA-256 in hex"),
    ("model_id", "nova", "model_id has an unexpected form"),
    ("published_by_run", "run-1", "published_by_run has an unexpected form"),
    ("published_by_run", 5, "published_by_run is not a string"),
])
def test_each_field_is_checked(key, value, expected):
    release = good()
    release[key] = value
    assert any(expected in problem for problem in validate(release)), validate(release)


def test_missing_and_extra_keys_are_reported():
    release = good()
    del release["policy_hash"]
    release["bucket"] = "x"
    problems = validate(release)
    assert "missing key policy_hash" in problems and "unexpected key bucket" in problems


def test_the_two_forms_of_the_zip_hash_must_agree():
    release = good()
    release["zip_sha256"] = "0" * 64
    assert any("not the same hash" in problem for problem in validate(release))


def test_an_account_id_or_a_bucket_name_cannot_hide_in_a_field():
    release = good()
    release["s3_version_id"] = "v111122223333"
    assert any("12 digits" in problem for problem in validate(release))
    release = good()
    release["s3_version_id"] = "tfstate-x"
    assert any("names a bucket" in problem for problem in validate(release))


def test_not_an_object():
    assert validate([]) == ["release.json is not a JSON object"]

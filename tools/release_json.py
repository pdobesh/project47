"""The shape of agent/release.json (PLAN.md, section 7), checked in one place.

`publish_zip.py` writes it, `release_pr.py` commits it, and a test checks the fixture of `infra-agent/`
against the same rules. The file is committed to a public repository, so besides the shape it must hold
no bucket name and no account ID (decision D5). Standard library only.
"""

from __future__ import annotations

import base64
import re

RELEASE_KEYS = (
    "version", "git_sha", "zip_sha256", "zip_sha256_base64", "s3_key", "s3_version_id", "prompt_hash",
    "tool_manifest_hash", "policy_hash", "model_id", "published_by_run",
)

HEX64 = re.compile(r"[0-9a-f]{64}")
PATTERNS = {
    "version": re.compile(r"[0-9]{4}\.[0-9]{2}\.[0-9]{2}-[0-9]+"),
    "git_sha": re.compile(r"[0-9a-f]{40}"),
    "s3_key": re.compile(r"agent/[A-Za-z0-9._-]+"),
    "s3_version_id": re.compile(r"[A-Za-z0-9._-]{1,128}"),
    "model_id": re.compile(r"[a-z0-9-]+\.[A-Za-z0-9.:-]+"),
    "published_by_run": re.compile(r"[0-9]+"),
}
# Fields that are not a hash: a 12-digit run in them could be an account ID.
TWELVE_DIGITS = re.compile(r"(?<![0-9])[0-9]{12}(?![0-9])")
BUCKET_PREFIXES = ("tfstate-", "rl-artifacts-")


def validate(release: object) -> list[str]:
    """Return the problems of a release.json object; an empty list means it may be committed."""
    if not isinstance(release, dict):
        return ["release.json is not a JSON object"]
    problems = []
    for key in sorted(set(RELEASE_KEYS) - set(release)):
        problems.append(f"missing key {key}")
    for key in sorted(set(release) - set(RELEASE_KEYS)):
        problems.append(f"unexpected key {key}")
    for key in RELEASE_KEYS:
        value = release.get(key)
        if key not in release:
            continue
        if not isinstance(value, str):
            problems.append(f"{key} is not a string")
            continue
        if key in PATTERNS:
            if not PATTERNS[key].fullmatch(value):
                problems.append(f"{key} has an unexpected form")
        elif key == "zip_sha256_base64":
            try:
                ok = len(base64.b64decode(value, validate=True)) == 32 and len(value) == 44
            except ValueError:
                ok = False
            if not ok:
                problems.append("zip_sha256_base64 is not the base64 of a SHA-256")
        elif not HEX64.fullmatch(value):
            problems.append(f"{key} is not a SHA-256 in hex")
        if key not in ("zip_sha256", "prompt_hash", "tool_manifest_hash", "policy_hash", "git_sha"):
            if TWELVE_DIGITS.search(value):
                problems.append(f"{key} holds a run of 12 digits, which could be an account ID")
        if any(prefix in value for prefix in BUCKET_PREFIXES):
            problems.append(f"{key} names a bucket")
    if (isinstance(release.get("zip_sha256"), str) and isinstance(release.get("zip_sha256_base64"), str)
            and HEX64.fullmatch(release["zip_sha256"])):
        try:
            if base64.b64decode(release["zip_sha256_base64"]).hex() != release["zip_sha256"]:
                problems.append("zip_sha256 and zip_sha256_base64 are not the same hash")
        except ValueError:
            pass
    return problems

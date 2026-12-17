#!/usr/bin/env python3
"""Upload the agent zip to S3, or reuse the version that is already there, and write release.json
(PLAN.md decision P4). This is the `publish` job of release.yml, as `rl-ci-agent-deploy`.

    python tools/publish_zip.py --zip build/agent.zip --draft build/release.draft.json --expect-sha256 H

1. The zip must be the one `package.yml` built and tested: its SHA-256 equals the one in
   release.draft.json and the `zip_sha256` output of the package job (--expect-sha256), and the draft
   was made at this commit, from a clean tree.
2. If the newest S3 version of the key already has the same SHA-256 (the checksum S3 stores), that
   version is reused: the same zip is never uploaded twice, so a re-run creates no new version.
3. Otherwise `put-object` with `--checksum-algorithm SHA256` and the expected checksum: S3 rejects a
   body that differs, and the answer must repeat the checksum.
4. release.json (the draft's hashes plus version, S3 version ID and run ID) goes to the job output
   `release_json` and to the job summary, with the command for `tools/release_pr.py`. It holds no bucket
   name. A job with AWS access uploads no artifact: a later job without AWS access does that.

Reading the key needs `s3:GetObject` only (the role has no `s3:ListBucket` on the artifacts bucket), so
S3 answers 403 and not 404 for a key that does not exist yet. Both count as "nothing to reuse"; if the
role really lacks a permission, the upload that follows fails with the exact error.

Environment: ACCOUNT_ID (the secret, for the bucket name), GITHUB_SHA, GITHUB_RUN_ID, GITHUB_RUN_NUMBER,
GITHUB_OUTPUT, GITHUB_STEP_SUMMARY. Standard library only.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ci_aws  # noqa: E402
from ci_aws import fail  # noqa: E402
from release_json import RELEASE_KEYS, validate  # noqa: E402

KEY = re.compile(r"agent/[A-Za-z0-9._-]+")
HEX64 = re.compile(r"[0-9a-f]{64}")
HEX40 = re.compile(r"[0-9a-f]{40}")
MISSING = ("404", "403", "Not Found", "Forbidden")


def load_draft(path: str) -> dict:
    try:
        draft = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise fail(f"cannot read the draft: {error.__class__.__name__}") from error
    if not isinstance(draft, dict):
        raise fail("the draft is not a JSON object")
    return draft


def check_inputs(data: bytes, draft: dict, expected: str, sha: str) -> tuple[str, str]:
    """Return (hex SHA-256, base64 SHA-256) of the zip after every comparison holds."""
    digest = hashlib.sha256(data)
    hex_, b64 = digest.hexdigest(), base64.b64encode(digest.digest()).decode()
    if not HEX64.fullmatch(expected):
        raise fail("--expect-sha256 is not a SHA-256 in hex")
    if hex_ != expected:
        raise fail("the zip is not the one the package job reported (SHA-256 differs)")
    if draft.get("zip_sha256") != hex_ or draft.get("zip_sha256_base64") != b64:
        raise fail("the zip does not match release.draft.json (SHA-256 differs)")
    if draft.get("zip_bytes") != len(data):
        raise fail("the zip does not match release.draft.json (size differs)")
    if draft.get("git_dirty") is not False:
        raise fail("release.draft.json says the tree was not clean when the zip was built")
    if not HEX40.fullmatch(sha) or draft.get("git_sha") != sha:
        raise fail("release.draft.json was not made at this commit")
    if not KEY.fullmatch(str(draft.get("s3_key", ""))):
        raise fail("the S3 key of the draft is not a file under agent/")
    return hex_, b64


def existing_version(bucket: str, key: str, b64: str, run) -> str | None:
    """The version ID of the newest object if it has this zip's checksum, else None."""
    code, out, err = ci_aws.aws(["s3api", "head-object", "--bucket", bucket, "--key", key,
                                 "--checksum-mode", "ENABLED", "--output", "json"], run)
    if code != 0:
        if any(word in err for word in MISSING):
            return None
        raise fail(f"aws s3api head-object failed (exit code {code}): {err.strip()[:400]}")
    try:
        head = json.loads(out)
    except json.JSONDecodeError as error:
        raise fail("aws s3api head-object returned no JSON") from error
    if head.get("ChecksumSHA256") == b64 and head.get("VersionId"):
        return str(head["VersionId"])
    return None


def upload(bucket: str, key: str, zip_path: str, b64: str, run) -> str:
    answer = ci_aws.aws_json(["s3api", "put-object", "--bucket", bucket, "--key", key, "--body", zip_path,
                              "--checksum-algorithm", "SHA256", "--checksum-sha256", b64], run)
    if answer.get("ChecksumSHA256") != b64:
        raise fail("S3 did not confirm the SHA-256 of the uploaded zip")
    version = answer.get("VersionId")
    if not version:
        raise fail("S3 returned no version ID: the artifacts bucket must be versioned")
    return str(version)


def version_name(env: dict[str, str], now: datetime | None = None) -> str:
    number = env.get("GITHUB_RUN_NUMBER", "")
    if not number.isdigit():
        raise fail("GITHUB_RUN_NUMBER is not a number: run this in a GitHub Actions job")
    return f"{(now or datetime.now(timezone.utc)):%Y.%m.%d}-{number}"


def build_release(draft: dict, version_id: str, env: dict[str, str], now: datetime | None = None) -> dict:
    run_id = env.get("GITHUB_RUN_ID", "")
    if not run_id.isdigit():
        raise fail("GITHUB_RUN_ID is not a number: run this in a GitHub Actions job")
    release = {
        "version": version_name(env, now),
        "git_sha": draft["git_sha"],
        "zip_sha256": draft["zip_sha256"],
        "zip_sha256_base64": draft["zip_sha256_base64"],
        "s3_key": draft["s3_key"],
        "s3_version_id": version_id,
        "prompt_hash": draft.get("prompt_hash"),
        "tool_manifest_hash": draft.get("tool_manifest_hash"),
        "policy_hash": draft.get("policy_hash"),
        "model_id": draft.get("model_id"),
        "published_by_run": run_id,
    }
    assert set(release) == set(RELEASE_KEYS)
    return release


def main(argv: list[str], env, run=subprocess.run, now: datetime | None = None) -> int:
    top = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    top.add_argument("--zip", required=True)
    top.add_argument("--draft", required=True)
    top.add_argument("--expect-sha256", required=True)
    args = top.parse_args(argv)
    env = dict(env)

    try:
        data = Path(args.zip).read_bytes()
    except OSError as error:
        raise fail(f"cannot read the zip: {error.__class__.__name__}") from error
    draft = load_draft(args.draft)
    hex_, b64 = check_inputs(data, draft, args.expect_sha256, env.get("GITHUB_SHA", ""))

    bucket, key = ci_aws.artifacts_bucket(env), draft["s3_key"]
    version_id = existing_version(bucket, key, b64, run)
    reused = version_id is not None
    if not reused:
        version_id = upload(bucket, key, args.zip, b64, run)

    release = build_release(draft, version_id, env, now)
    problems = validate(release)
    if problems:
        raise fail("release.json is not valid: " + "; ".join(problems))
    compact = json.dumps(release, separators=(",", ":"), sort_keys=True)
    ci_aws.write_output("release_json", compact, env)
    ci_aws.write_output("zip_sha256", hex_, env)

    what = "reused the S3 version that already holds this zip" if reused else "uploaded a new S3 version"
    print(f"{what}: {key} version {version_id}")
    print(f"release {release['version']} of commit {release['git_sha'][:7]}, zip SHA-256 {hex_}")
    ci_aws.write_summary(
        "### agent zip published\n\n"
        f"| | |\n|---|---|\n| release | `{release['version']}` |\n| zip SHA-256 | `{hex_}` |\n"
        f"| S3 | `{key}`, version `{version_id}` ({'reused' if reused else 'uploaded'}) |\n"
        f"| commit | `{release['git_sha']}` |\n\n"
        f"Open the release pull request: `python tools/release_pr.py {release['published_by_run']}`", env)
    return 0


if __name__ == "__main__":
    sys.exit(ci_aws.run_main(main, sys.argv[1:]))

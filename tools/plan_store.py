#!/usr/bin/env python3
"""Keep the saved Terraform plan of the apply job in S3, never as a GitHub artifact (PLAN.md decision D5).

    python tools/plan_store.py put    --plan "$RUNNER_TEMP/tfplan"        # plan job, on main
    python tools/plan_store.py get    --key K --sha256 H --out "$RUNNER_TEMP/tfplan"   # apply job
    python tools/plan_store.py delete --key K                             # apply job, after the apply
    python tools/plan_store.py stamp                                      # apply job, before the apply

A saved plan holds every value of the plan, sensitive ones included, and any signed-in GitHub user can
download the artifacts of a public repository. So the plan goes to
`project47/plans/<sha256>-<run id>-<attempt>.tfplan` in the state bucket (the plan role may only write
there, the deploy role may only read and delete there). The plan job publishes the file's SHA-256 and
the key as job outputs; the apply job reads the file back and refuses it unless its SHA-256 is the
published one, so a plan that was swapped or changed in S3 is never applied.

The key holds no bucket and no account ID. The environment is ACCOUNT_ID (the secret, for the bucket
name), GITHUB_RUN_ID, GITHUB_RUN_ATTEMPT, GITHUB_OUTPUT and GITHUB_STEP_SUMMARY. Standard library only.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ci_aws  # noqa: E402
from ci_aws import Failure, fail  # noqa: E402

PREFIX = "project47/plans/"
KEY = re.compile(r"project47/plans/([0-9a-f]{64})-([0-9]+)-([0-9]+)\.tfplan")
SHA256 = re.compile(r"[0-9a-f]{64}")


def plan_key(sha256: str, env: dict[str, str]) -> str:
    run_id, attempt = env.get("GITHUB_RUN_ID", ""), env.get("GITHUB_RUN_ATTEMPT", "")
    if not (run_id.isdigit() and attempt.isdigit()):
        raise fail("GITHUB_RUN_ID or GITHUB_RUN_ATTEMPT is not a number: run this in a GitHub Actions job")
    return f"{PREFIX}{sha256}-{run_id}-{attempt}.tfplan"


def checked_key(key: str, sha256: str) -> None:
    match = KEY.fullmatch(key)
    if not match:
        raise fail(f"plan key is not under {PREFIX} in the expected form")
    if match.group(1) != sha256:
        raise fail("plan key and plan SHA-256 do not belong together")


def put(args, env, run=subprocess.run) -> int:
    data = Path(args.plan).read_bytes()
    if not data:
        raise fail("the plan file is empty")
    digest = hashlib.sha256(data)
    sha256, b64 = digest.hexdigest(), base64.b64encode(digest.digest()).decode()
    key = plan_key(sha256, env)
    answer = ci_aws.aws_json(
        ["s3api", "put-object", "--bucket", ci_aws.state_bucket(env), "--key", key, "--body", args.plan,
         "--checksum-algorithm", "SHA256", "--checksum-sha256", b64], run)
    if answer.get("ChecksumSHA256") != b64:
        raise fail("S3 did not confirm the SHA-256 of the stored plan")
    ci_aws.write_output("plan_sha256", sha256, env)
    ci_aws.write_output("plan_key", key, env)
    print(f"plan stored: {key} ({len(data)} bytes)")
    ci_aws.write_summary(f"Saved plan `{key}` (SHA-256 `{sha256}`).", env)
    return 0


def get(args, env, run=subprocess.run) -> int:
    if not SHA256.fullmatch(args.sha256):
        raise fail("--sha256 is not a SHA-256 in hex")
    checked_key(args.key, args.sha256)
    out = Path(args.out)
    out.unlink(missing_ok=True)
    ci_aws.aws_json(["s3api", "get-object", "--bucket", ci_aws.state_bucket(env), "--key", args.key, str(out)], run)
    found = hashlib.sha256(out.read_bytes()).hexdigest()
    if found != args.sha256:
        out.unlink(missing_ok=True)
        raise fail("the plan in S3 is not the plan the plan job published (SHA-256 differs): not applying it")
    print(f"plan fetched and verified: SHA-256 {found}")
    return 0


def delete(args, env, run=subprocess.run) -> int:
    match = KEY.fullmatch(args.key)
    if not match:
        raise fail(f"plan key is not under {PREFIX} in the expected form")
    ci_aws.aws_json(["s3api", "delete-object", "--bucket", ci_aws.state_bucket(env), "--key", args.key], run)
    print(f"plan deleted: {args.key}")
    return 0


def stamp(args, env, run=subprocess.run) -> int:
    """`apply_started_at` of the rollback test (PLAN.md B2): the moment right before `terraform apply`."""
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"apply_started_at={now}")
    ci_aws.write_summary(f"apply_started_at: `{now}`", env)
    return 0


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = top.add_subparsers(dest="command", required=True)
    one = commands.add_parser("put", help="store the saved plan and publish its SHA-256 and key")
    one.add_argument("--plan", required=True)
    two = commands.add_parser("get", help="fetch the plan and check its SHA-256")
    two.add_argument("--key", required=True)
    two.add_argument("--sha256", required=True)
    two.add_argument("--out", required=True)
    three = commands.add_parser("delete", help="delete the stored plan")
    three.add_argument("--key", required=True)
    commands.add_parser("stamp", help="write apply_started_at to the job summary")
    return top


COMMANDS = {"put": put, "get": get, "delete": delete, "stamp": stamp}


def main(argv: list[str], env) -> int:
    args = parser().parse_args(argv)
    try:
        return COMMANDS[args.command](args, dict(env))
    except OSError as error:
        raise fail(f"file error: {error.__class__.__name__}") from error


if __name__ == "__main__":
    sys.exit(ci_aws.run_main(main, sys.argv[1:]))

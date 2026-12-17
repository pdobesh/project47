"""The one way the CI helper tools call the AWS CLI (PLAN.md, section 5; decisions D4 and D5).

`plan_store.py` and `publish_zip.py` run in jobs with AWS access, where GitHub holds no credential and
the job's role comes from tools/oidc_env.sh (the AWS CLI reads the web identity from the environment).
Every message that leaves these tools goes through tools/mask.py first: job logs and summaries of this
repository are public. Standard library only: a job with AWS access installs nothing.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mask import mask  # noqa: E402

REGION = "eu-north-1"


class Failure(Exception):
    """An expected failure; the message is already masked."""


def fail(message: str) -> Failure:
    return Failure(mask(message))


def account_id(env: dict[str, str]) -> str:
    value = env.get("ACCOUNT_ID", "")
    if not re.fullmatch(r"[0-9]{12}", value):
        raise fail("ACCOUNT_ID is empty or not 12 digits: pass the secret in the step's env")
    return value


def state_bucket(env: dict[str, str]) -> str:
    return f"tfstate-{account_id(env)}-{REGION}"


def artifacts_bucket(env: dict[str, str]) -> str:
    return f"rl-artifacts-{account_id(env)}-{REGION}"


def aws(args: list[str], run=subprocess.run) -> tuple[int, str, str]:
    """Run `aws <args>` and return (exit code, stdout, stderr). Output is not masked here: callers decide
    what to print, and print only masked text."""
    proc = run(["aws", *args], capture_output=True, text=True, check=False, env=os.environ.copy())
    return proc.returncode, proc.stdout, proc.stderr


def aws_json(args: list[str], run=subprocess.run) -> dict:
    code, out, err = aws([*args, "--output", "json"], run)
    if code != 0:
        # the AWS CLI's error text names the operation and the error code; it goes through the mask
        raise fail(f"aws {' '.join(args[:2])} failed (exit code {code}): {err.strip()[:400]}")
    try:
        data = json.loads(out or "{}")
    except json.JSONDecodeError as error:
        raise fail(f"aws {' '.join(args[:2])} returned no JSON") from error
    if not isinstance(data, dict):
        raise fail(f"aws {' '.join(args[:2])} returned an unexpected answer")
    return data


def write_output(name: str, value: str, env: dict[str, str]) -> None:
    """Append `name=value` to $GITHUB_OUTPUT. Values here are hashes, keys without a bucket, and JSON of
    release.json: nothing secret, nothing with the account ID."""
    path = env.get("GITHUB_OUTPUT")
    if not path:
        return
    if "\n" in value or "\r" in value:
        raise fail(f"output {name} would span lines")
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(f"{name}={value}\n")


def write_summary(text: str, env: dict[str, str]) -> None:
    path = env.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(mask(text) + "\n")


def run_main(main, argv: list[str]) -> int:
    try:
        return main(argv, os.environ)
    except Failure as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

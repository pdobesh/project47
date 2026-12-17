"""Tests of tools/oidc_env.sh with fake `curl` and `aws` on PATH. Linux only (ci runs them)."""

import base64
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32" or shutil.which("bash") is None,
                                reason="bash script: runs on Linux (ci, WSL)")

REPO = Path(__file__).resolve().parents[2]
ACCOUNT = "111122223333"
REQUEST_TOKEN = "request-token-value-that-must-stay-hidden"
CLAIMS = {
    "sub": "repo:pdobesh@354404008/project47@1499406547:pull_request",
    "aud": "sts.amazonaws.com",
    "event_name": "pull_request",
    "ref": "refs/pull/7/merge",
    "workflow": "terraform",
    "job_workflow_ref": "pdobesh/project47/.github/workflows/terraform.yml@refs/pull/7/merge",
    "repository_id": "1499406547",
    "jti": "unique-token-id-never-shown",
}


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


JWT = ".".join([_b64(b'{"alg":"RS256","typ":"JWT"}'), _b64(json.dumps(CLAIMS).encode()), _b64(b"signature")])

FAKE_CURL = """#!/usr/bin/env bash
printf '%s\\n' "$@" > "$FAKE_DIR/curl.args"
cat > "$FAKE_DIR/curl.stdin"
out=""
while [ $# -gt 0 ]; do
  if [ "$1" = "-o" ]; then out="$2"; shift; fi
  shift
done
[ -n "${FAKE_CURL_FAIL:-}" ] && exit 22
printf '{"value": "%s"}' "$FAKE_JWT" > "$out"
"""

FAKE_AWS = """#!/usr/bin/env bash
if [ -n "${FAKE_AWS_FAIL:-}" ]; then
  echo "An error occurred (AccessDenied) when calling the AssumeRoleWithWebIdentity operation: $AWS_ROLE_ARN" >&2
  exit 254
fi
role="${AWS_ROLE_ARN##*/}"
echo "arn:aws:sts::$FAKE_ACCOUNT:assumed-role/$role/$AWS_ROLE_SESSION_NAME"
"""


@pytest.fixture
def job(tmp_path):
    fake = tmp_path / "bin"
    fake.mkdir()
    for name, text in (("curl", FAKE_CURL), ("aws", FAKE_AWS)):
        path = fake / name
        path.write_text(text, encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
    runner_temp = tmp_path / "runner-temp"
    runner_temp.mkdir()
    env = {
        "PATH": f"{fake}:{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "FAKE_DIR": str(fake),
        "FAKE_JWT": JWT,
        "FAKE_ACCOUNT": ACCOUNT,
        "ACCOUNT_ID": ACCOUNT,
        "ACTIONS_ID_TOKEN_REQUEST_URL": "https://token.example.test/oidc?api-version=2.0",
        "ACTIONS_ID_TOKEN_REQUEST_TOKEN": REQUEST_TOKEN,
        "RUNNER_TEMP": str(runner_temp),
        "GITHUB_ENV": str(tmp_path / "github_env"),
        "GITHUB_RUN_ID": "7001",
        "GITHUB_RUN_ATTEMPT": "2",
    }
    return {"env": env, "fake": fake, "runner_temp": runner_temp, "github_env": tmp_path / "github_env"}


def run(job, *args, **env):
    full_env = {**job["env"], **env}
    full_env = {k: v for k, v in full_env.items() if v is not None}
    return subprocess.run(["bash", "tools/oidc_env.sh", *args], cwd=REPO, env=full_env,
                          capture_output=True, text=True, timeout=60)


def test_success_writes_the_role_variables_and_never_prints_the_token(job):
    result = run(job, "rl-ci-agent-plan")
    assert result.returncode == 0, result.stderr
    out = result.stdout + result.stderr

    # The token appears exactly once, in the ::add-mask:: command that the runner consumes.
    assert out.count(JWT) == 1 and f"::add-mask::{JWT}\n" in result.stdout
    assert REQUEST_TOKEN not in out
    assert ACCOUNT not in out and "<account-id>" in out
    assert "unique-token-id-never-shown" not in out
    assert "ID token claims: aud, event_name, job_workflow_ref, jti, ref, repository_id, sub, workflow" in out
    assert "  job_workflow_ref = pdobesh/project47/.github/workflows/terraform.yml@refs/pull/7/merge" in out
    assert "Assumed role: arn:aws:sts::<account-id>:assumed-role/rl-ci-agent-plan/gha-7001-2" in out

    variables = dict(line.split("=", 1) for line in job["github_env"].read_text().splitlines())
    token_file = Path(variables["AWS_WEB_IDENTITY_TOKEN_FILE"])
    assert variables == {
        "AWS_ROLE_ARN": f"arn:aws:iam::{ACCOUNT}:role/rl/ci/rl-ci-agent-plan",
        "AWS_WEB_IDENTITY_TOKEN_FILE": str(job["runner_temp"] / "oidc" / "rl-ci-agent-plan.jwt"),
        "AWS_ROLE_SESSION_NAME": "gha-7001-2",
        "AWS_REGION": "eu-north-1",
        "AWS_DEFAULT_REGION": "eu-north-1",
        "MASK_ACCOUNT_ID": ACCOUNT,
    }
    assert token_file.read_text() == JWT
    assert stat.S_IMODE(token_file.stat().st_mode) == 0o600
    # Only the token file is left behind: the raw response, which also holds the token, is deleted.
    assert sorted(p.name for p in (job["runner_temp"] / "oidc").iterdir()) == ["rl-ci-agent-plan.jwt"]

    # The request token went through stdin, never through the arguments; the audience is fixed.
    args = (job["fake"] / "curl.args").read_text()
    assert REQUEST_TOKEN not in args
    assert "audience=sts.amazonaws.com" in args and "--proto\n=https" in args
    assert (job["fake"] / "curl.stdin").read_text() == f"Authorization: bearer {REQUEST_TOKEN}\n"


def test_refused_assume_role_fails_masked_and_exports_nothing(job):
    result = run(job, "rl-ci-agent-deploy", FAKE_AWS_FAIL="1")
    assert result.returncode == 1
    assert "AssumeRoleWithWebIdentity into rl-ci-agent-deploy was refused" in result.stderr
    assert ACCOUNT not in result.stdout + result.stderr
    assert not job["github_env"].exists()


@pytest.mark.parametrize("args, env, code, message", [
    ((), {}, 2, "unknown role"),
    (("rl-ci-admin",), {}, 2, "unknown role"),
    (("rl-ci-agent-plan rl-ci-agent-deploy",), {}, 2, "unknown role"),
    (("rl-ci-agent",), {}, 2, "unknown role"),
    (("rl-ci-plan",), {}, 2, "unknown role"),
    (("rl-agent",), {}, 2, "unknown role"),
    (("rl-ci-agent-plan",), {"ACCOUNT_ID": None}, 1, "ACCOUNT_ID is empty"),
    (("rl-ci-agent-plan",), {"ACCOUNT_ID": "12345678901"}, 1, "not 12 digits"),
    (("rl-ci-agent-plan",), {"ACTIONS_ID_TOKEN_REQUEST_URL": None}, 1, "id-token: write"),
    (("rl-ci-agent-plan",), {"AWS_ACCESS_KEY_ID": "AKIAIOSFODNN7EXAMPLE"}, 1, "static AWS credentials"),
    (("rl-ci-agent-plan",), {"AWS_PROFILE": "tf-admin"}, 1, "static AWS credentials"),
    (("rl-ci-agent-plan",), {"FAKE_CURL_FAIL": "1"}, 1, "token request failed"),
    (("rl-ci-agent-plan",), {"FAKE_JWT": "not-a-jwt"}, 1, "no usable token"),
    (("rl-ci-agent-plan",), {"GITHUB_RUN_ID": "1;id"}, 1, "unexpected run ID"),
])
def test_refusals(job, args, env, code, message):
    result = run(job, *args, **env)
    assert result.returncode == code, result.stdout + result.stderr
    assert message in result.stderr
    assert not job["github_env"].exists()
    assert ACCOUNT not in result.stdout + result.stderr

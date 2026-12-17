#!/usr/bin/env bash
# Give one GitHub Actions job AWS credentials through OIDC (PLAN.md decisions D1, D4 and D5; the
# pattern of Brief 5b). This is the only place that touches the job's ID token.
#
#     - env:
#         ACCOUNT_ID: ${{ secrets.ACCOUNT_ID }}
#       run: bash tools/oidc_env.sh rl-ci-agent-plan
#
# The role is one of the two under /rl/ci/ that bootstrap/ defines: rl-ci-agent-plan (the plan job of
# terraform.yml) or rl-ci-agent-deploy (the apply job of terraform.yml and the publish job of
# release.yml, both in the environment prod). tools/check_workflows.py checks which job may name which.
#
# What it does:
# 1. Requests an ID token for the audience sts.amazonaws.com. The request token is sent as a header
#    read from stdin, so it never shows up in a process list.
# 2. Registers the ID token with ::add-mask:: and writes it to a mode-600 file under $RUNNER_TEMP.
#    It never prints the token.
# 3. Prints, masked, the names of the token's claims and the values the trust policy checks (sub,
#    workflow, ref, environment, ...). That is the evidence PLAN.md B1 asks for, and it explains a
#    refused AssumeRoleWithWebIdentity.
# 4. Calls `aws sts get-caller-identity` once, so a trust failure stops the job here.
# 5. Writes AWS_ROLE_ARN, AWS_WEB_IDENTITY_TOKEN_FILE, AWS_ROLE_SESSION_NAME, AWS_REGION,
#    AWS_DEFAULT_REGION and MASK_ACCOUNT_ID to $GITHUB_ENV. Terraform and the AWS CLI in later steps
#    assume the role themselves from these variables.
set +x
set -euo pipefail

readonly REGION="eu-north-1"
readonly AUDIENCE="sts.amazonaws.com"
here="$(cd "$(dirname "$0")" && pwd)"

fail() {
  echo "oidc_env: $*" >&2
  exit 1
}

role="${1:-}"
case "$role" in
  rl-ci-agent-plan | rl-ci-agent-deploy) ;;
  *)
    echo "oidc_env: unknown role '${role}'; allowed: rl-ci-agent-plan, rl-ci-agent-deploy" >&2
    exit 2
    ;;
esac

# Never print ACCOUNT_ID itself, not even in an error.
[[ "${ACCOUNT_ID:-}" =~ ^[0-9]{12}$ ]] || fail "ACCOUNT_ID is empty or not 12 digits: pass the secret ACCOUNT_ID in the step's env"
[ -n "${ACTIONS_ID_TOKEN_REQUEST_URL:-}" ] && [ -n "${ACTIONS_ID_TOKEN_REQUEST_TOKEN:-}" ] ||
  fail "no ID token available: the job needs 'permissions: id-token: write' (runs from forks never get one)"
for name in RUNNER_TEMP GITHUB_ENV GITHUB_RUN_ID GITHUB_RUN_ATTEMPT; do
  [ -n "${!name:-}" ] || fail "$name is not set: run this in a GitHub Actions job"
done
[[ "$GITHUB_RUN_ID" =~ ^[0-9]+$ && "$GITHUB_RUN_ATTEMPT" =~ ^[0-9]+$ ]] || fail "unexpected run ID or attempt"
# Static credentials or a profile would win over the web identity in the AWS SDKs and the CLI.
for name in AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN AWS_PROFILE; do
  [ -z "${!name:-}" ] || fail "static AWS credentials or a profile ($name) are set in this job: GitHub holds no AWS credential"
done

umask 077
dir="$RUNNER_TEMP/oidc"
mkdir -p "$dir"
token_file="$dir/$role.jwt"
response="$dir/$role.response.json"
claims="$dir/$role.claims.txt"
identity="$dir/$role.identity.txt"
trap 'rm -f "$response" "$claims" "$identity"' EXIT

printf 'Authorization: bearer %s\n' "$ACTIONS_ID_TOKEN_REQUEST_TOKEN" |
  curl -fsS --proto '=https' --tlsv1.2 --retry 3 --max-time 30 -H @- -o "$response" \
    "${ACTIONS_ID_TOKEN_REQUEST_URL}&audience=${AUDIENCE}" ||
  fail "the ID token request failed"

# Extract and check the token, register the mask, write the token file and the claim summary.
# The ::add-mask:: line goes straight to the runner (it is not shown in the log); the claim summary
# goes to a file that is printed through mask.py.
python3 - "$response" "$token_file" "$claims" << 'PY'
import base64
import json
import os
import re
import sys

response, token_file, claims_file = sys.argv[1:4]
# Claims shown in the log. All of them are public facts about this repository and run; the token's
# signature and its unique ID (jti) are never shown.
SHOWN = ("sub", "aud", "event_name", "ref", "ref_type", "environment", "workflow", "workflow_ref",
         "job_workflow_ref", "repository_id", "repository_owner_id", "runner_environment")

with open(response, encoding="utf-8") as handle:
    token = json.load(handle).get("value", "")
if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", token):
    sys.exit("oidc_env: the token service returned no usable token")
print(f"::add-mask::{token}", flush=True)

fd = os.open(token_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w", encoding="ascii") as handle:
    handle.write(token)

payload = token.split(".")[1]
claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
lines = ["ID token claims: " + ", ".join(sorted(claims))]
lines += [f"  {name} = {claims[name]}" for name in SHOWN if name in claims]
with open(claims_file, "w", encoding="utf-8") as handle:
    handle.write("\n".join(lines) + "\n")
PY

export MASK_ACCOUNT_ID="$ACCOUNT_ID"
python3 "$here/mask.py" "$claims"

role_arn="arn:aws:iam::${ACCOUNT_ID}:role/rl/ci/${role}"
session="gha-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}"
export AWS_ROLE_ARN="$role_arn" AWS_WEB_IDENTITY_TOKEN_FILE="$token_file" AWS_ROLE_SESSION_NAME="$session"
export AWS_REGION="$REGION" AWS_DEFAULT_REGION="$REGION"

if command -v aws > /dev/null; then
  if aws sts get-caller-identity --query Arn --output text > "$identity" 2>&1; then
    printf 'Assumed role: '
    python3 "$here/mask.py" "$identity"
  else
    echo "oidc_env: AssumeRoleWithWebIdentity into $role was refused:" >&2
    python3 "$here/mask.py" "$identity" >&2
    exit 1
  fi
else
  echo "oidc_env: no AWS CLI on this runner; the first Terraform call checks the role"
fi

{
  printf 'AWS_ROLE_ARN=%s\n' "$role_arn"
  printf 'AWS_WEB_IDENTITY_TOKEN_FILE=%s\n' "$token_file"
  printf 'AWS_ROLE_SESSION_NAME=%s\n' "$session"
  printf 'AWS_REGION=%s\n' "$REGION"
  printf 'AWS_DEFAULT_REGION=%s\n' "$REGION"
  printf 'MASK_ACCOUNT_ID=%s\n' "$ACCOUNT_ID"
} >> "$GITHUB_ENV"
echo "oidc_env: later steps of this job use $role"

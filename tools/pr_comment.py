#!/usr/bin/env python3
"""Create or update the one Terraform plan comment of a pull request (PLAN.md, section 5: the `plan` job of terraform.yml).

    python tools/pr_comment.py --pr 7 --init-code 0 --plan-code 2 \\
        --log "$RUNNER_TEMP/tf.log" --stats "$RUNNER_TEMP/stats.json"

The comment is found by a marker and updated in place, so a pull request has one plan comment and not
one per push. Only a comment written by github-actions[bot] is updated: anybody can write the marker
into a comment of their own.

Pull request comments of this repository are public. The whole body goes through tools/mask.py
(MASK_ACCOUNT_ID, set by tools/oidc_env.sh) right before it is sent, even though the log was masked
already.

Environment: GITHUB_TOKEN (pull-requests: write), GITHUB_REPOSITORY, GITHUB_API_URL, GITHUB_SERVER_URL,
GITHUB_RUN_ID, GITHUB_RUN_ATTEMPT, HEAD_SHA (head commit of the pull request), MASK_ACCOUNT_ID.
Standard library only: a job with AWS access installs nothing.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mask import mask  # noqa: E402

MARKER = "<!-- project47:terraform-plan:infra-agent -->"
BOT = "github-actions[bot]"
# GitHub refuses comments over 65,536 characters; keep room for the frame around the log.
LOG_LIMIT = 60_000
LOG_HEAD = 20_000
MAX_PAGES = 30


class Failure(Exception):
    pass


def outcome(init_code: str, plan_code: str, stats: dict | None) -> tuple[str, bool]:
    """Result line of the comment and whether it is a failure."""
    if plan_code == "0":
        return "No changes. `infra-agent/` matches the configuration.", False
    if plan_code == "2":
        return f"Plan: {stats['summary'] if stats else 'changes (summary missing)'}.", False
    if plan_code:
        return f"`terraform plan` failed (exit code {plan_code}).", True
    if init_code and init_code != "0":
        return f"`terraform init` failed (exit code {init_code}).", True
    return "The job stopped before `terraform init`: see the job log.", True


def shorten(text: str) -> str:
    if len(text) <= LOG_LIMIT:
        return text
    tail = LOG_LIMIT - LOG_HEAD
    cut = len(text) - LOG_LIMIT
    return f"{text[:LOG_HEAD]}\n\n[... {cut} characters cut ...]\n\n{text[-tail:]}"


def fenced(text: str) -> str:
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}text\n{text.rstrip()}\n{fence}"


def build_body(init_code: str, plan_code: str, log: str, stats: dict | None, env: dict) -> str:
    result, failed = outcome(init_code, plan_code, stats)
    lines = [MARKER, "### Terraform plan: `infra-agent`", "", f"**Result:** {result}"]
    if stats and plan_code in ("0", "2"):
        lines.append(f"**Cost:** {stats['cost']}")
    head = env.get("HEAD_SHA", "")
    run_id, attempt = env.get("GITHUB_RUN_ID", ""), env.get("GITHUB_RUN_ATTEMPT", "")
    server, repo = env.get("GITHUB_SERVER_URL", "https://github.com"), env.get("GITHUB_REPOSITORY", "")
    where = []
    if re.fullmatch(r"[0-9a-f]{40}", head):
        where.append(f"head commit `{head[:12]}`")
    if run_id.isdigit() and attempt.isdigit():
        where.append(f"[run {run_id}, attempt {attempt}]({server}/{repo}/actions/runs/{run_id}/attempts/{attempt})")
    if where:
        lines.append("Planned for " + ", ".join(where) + ".")
    lines += [
        "",
        "This plan is never applied. After the merge, `terraform.yml` plans `main` again, keeps that plan "
        "file in the state bucket and waits for approval in environment `prod`.",
        "",
        f"<details{' open' if failed else ''}><summary>Output of init and plan (account IDs masked)</summary>",
        "",
        fenced(shorten(log.replace("\r", ""))) if log.strip() else "_No output was captured._",
        "",
        "</details>",
    ]
    return "\n".join(lines) + "\n"


def api(method: str, url: str, token: str, payload: dict | None = None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "User-Agent": "project47-pr-comment",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    try:
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 - https only, checked
            return json.load(response)
    except urllib.error.HTTPError as exc:
        raise Failure(f"GitHub API {method} {url.split('?')[0]} returned {exc.code}") from None
    except urllib.error.URLError as exc:
        raise Failure(f"GitHub API {method} {url.split('?')[0]} failed: {exc.reason}") from None


def find_comment(base: str, token: str) -> dict | None:
    for page in range(1, MAX_PAGES + 1):
        comments = api("GET", f"{base}/comments?per_page=100&page={page}", token)
        for comment in comments:
            if (comment.get("user") or {}).get("login") == BOT and (comment.get("body") or "").startswith(MARKER):
                return comment
        if len(comments) < 100:
            return None
    return None


def post(pr: str, body: str, env: dict) -> str:
    token = env.get("GITHUB_TOKEN", "")
    repo = env.get("GITHUB_REPOSITORY", "")
    api_url = env.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
    if not token:
        raise Failure("GITHUB_TOKEN is not set")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise Failure("GITHUB_REPOSITORY is missing or malformed")
    if not api_url.startswith("https://"):
        raise Failure("GITHUB_API_URL must use https")
    base = f"{api_url}/repos/{repo}/issues/{pr}"
    existing = find_comment(base, token)
    if existing:
        comment = api("PATCH", f"{api_url}/repos/{repo}/issues/comments/{int(existing['id'])}", token, {"body": body})
        return f"Updated the plan comment: {comment.get('html_url', '')}"
    comment = api("POST", f"{base}/comments", token, {"body": body})
    return f"Created the plan comment: {comment.get('html_url', '')}"


def main(argv: list[str], env: dict | None = None) -> int:
    env = dict(os.environ if env is None else env)
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pr", required=True, help="pull request number")
    parser.add_argument("--init-code", default="", help="exit code of terraform init, empty if it did not run")
    parser.add_argument("--plan-code", default="", help="exit code of terraform plan -detailed-exitcode")
    parser.add_argument("--log", required=True, help="file with the output of init and plan")
    parser.add_argument("--stats", help="output of tools/plan_stats.py")
    args = parser.parse_args(argv)

    if not re.fullmatch(r"[1-9][0-9]*", args.pr):
        print("pr_comment: --pr must be a pull request number", file=sys.stderr)
        return 2
    account_id = env.get("MASK_ACCOUNT_ID") or None
    if account_id and not re.fullmatch(r"\d{12}", account_id):
        print("pr_comment: MASK_ACCOUNT_ID must be exactly 12 digits", file=sys.stderr)
        return 2

    log_path = Path(args.log)
    log = log_path.read_text(encoding="utf-8", errors="replace") if log_path.is_file() else ""
    stats = None
    if args.stats and Path(args.stats).is_file():
        try:
            stats = json.loads(Path(args.stats).read_text(encoding="utf-8"))
        except ValueError:
            stats = None
    body = mask(build_body(args.init_code, args.plan_code, log, stats, env), account_id)
    try:
        print(post(args.pr, body, env))
    except Failure as exc:
        print(f"pr_comment: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

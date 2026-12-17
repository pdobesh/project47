#!/usr/bin/env python3
"""Turn the `release-json` of a published agent zip into the release pull request (PLAN.md, decisions
P4 and T6). Two commands.

In `release.yml`, a job without AWS access (`publish` may not upload an artifact):

    RELEASE_JSON='...' python tools/release_pr.py write-artifact --out release-json

On a laptop, as the owner or as Claude with the owner's `gh` login (a pull request opened with the
workflow token would not start the plan workflow):

    python tools/release_pr.py 12345678901            # run ID of the release.yml run

It downloads the artifact `release-json` of that run, checks it (tools/release_json.py), refuses a
run that did not publish this commit's zip, commits `agent/release.json` on the branch
`release/<version>` made from `origin/main`, pushes the branch and opens the pull request. Merging
that pull request makes `terraform.yml` plan the new runtime version; the owner approves the apply.

Standard library only. It never touches a branch other than `release/<version>` and never uses a force.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from release_json import validate  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
TARGET = "agent/release.json"
RUN_ID = re.compile(r"[0-9]{6,20}")


class Failure(Exception):
    pass


def write_artifact(args, env) -> int:
    try:
        release = json.loads(env.get("RELEASE_JSON", ""))
    except json.JSONDecodeError as error:
        raise Failure("RELEASE_JSON is not JSON") from error
    problems = validate(release)
    if problems:
        raise Failure("release.json is not valid: " + "; ".join(problems))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "release.json").write_text(json.dumps(release, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {out / 'release.json'} for release {release['version']}")
    return 0


def git(*args: str, run=subprocess.run, cwd: Path = REPO) -> str:
    proc = run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise Failure(f"git {args[0]} failed: {proc.stderr.strip()[:300]}")
    return proc.stdout.strip()


def gh(*args: str, run=subprocess.run) -> str:
    proc = run(["gh", *args], cwd=REPO, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise Failure(f"gh {args[0]} {args[1]} failed: {proc.stderr.strip()[:300]}")
    return proc.stdout.strip()


def body(release: dict, run_id: str) -> str:
    return (
        f"Release `{release['version']}` of the agent zip, published by release.yml run {run_id}.\n\n"
        "## What merging does\n"
        "`terraform.yml` plans `infra-agent/` with this `agent/release.json`: the plan must show the runtime "
        "updated in place (a new runtime version) and nothing else. After the merge the owner approves the "
        "apply in the environment `prod`. The endpoint `live` stays on `live_version`; moving it is the "
        "next pull request (decision T6).\n\n"
        f"- commit: `{release['git_sha']}`\n"
        f"- zip SHA-256: `{release['zip_sha256']}`\n"
        f"- S3: `{release['s3_key']}`, version `{release['s3_version_id']}`\n"
        f"- prompt hash: `{release['prompt_hash']}`\n"
        f"- model: `{release['model_id']}`\n\n"
        "Opened with `tools/release_pr.py`.\n"
    )


def open_pr(args, env, run=subprocess.run) -> int:
    run_id = args.run_id
    if not RUN_ID.fullmatch(run_id):
        raise Failure("the run ID is a number such as 12345678901")
    git("fetch", "origin", "main", run=run)
    if git("status", "--porcelain", "--untracked-files=no", run=run):
        raise Failure("the working tree has changes: commit or stash them first")
    info = json.loads(gh("run", "view", run_id, "--json", "workflowName,headBranch,conclusion", run=run) or "{}")
    if (info.get("workflowName"), info.get("headBranch"), info.get("conclusion")) != ("release", "main", "success"):
        raise Failure("that run is not a successful run of release.yml on main")
    with tempfile.TemporaryDirectory() as folder:
        gh("run", "download", run_id, "--name", "release-json", "--dir", folder, run=run)
        path = Path(folder) / "release.json"
        try:
            release = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise Failure("the artifact release-json holds no readable release.json") from error
    problems = validate(release)
    if problems:
        raise Failure("release.json is not valid: " + "; ".join(problems))
    if release["published_by_run"] != run_id:
        raise Failure("release.json was published by another run than the one given")
    on_main = git("rev-parse", "origin/main", run=run)
    if release["git_sha"] != on_main:
        try:
            git("merge-base", "--is-ancestor", release["git_sha"], "origin/main", run=run)
        except Failure as error:
            raise Failure("the commit of the release is not on origin/main") from error
    branch = f"release/{release['version']}"
    git("switch", "--create", branch, "origin/main", run=run)
    (REPO / TARGET).write_text(json.dumps(release, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    git("add", TARGET, run=run)
    git("commit", "--message", f"Release {release['version']} of the agent zip\n\nrelease.yml run {run_id}.", run=run)
    git("push", "--set-upstream", "origin", branch, run=run)
    url = gh("pr", "create", "--base", "main", "--head", branch,
             "--title", f"Release {release['version']} of the agent zip", "--body", body(release, run_id), run=run)
    print(url)
    return 0


def main(argv: list[str], env=os.environ, run=subprocess.run) -> int:
    if argv and argv[0] == "write-artifact":
        top = argparse.ArgumentParser(prog="release_pr.py write-artifact")
        top.add_argument("--out", required=True)
        args = top.parse_args(argv[1:])
        handler = lambda: write_artifact(args, dict(env))  # noqa: E731
    else:
        top = argparse.ArgumentParser(description=__doc__.splitlines()[0])
        top.add_argument("run_id", help="run ID of the release.yml run that published the zip")
        args = top.parse_args(argv)
        handler = lambda: open_pr(args, dict(env), run)  # noqa: E731
    try:
        return handler()
    except Failure as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

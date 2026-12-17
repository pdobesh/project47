#!/usr/bin/env python3
"""Measure a rollback of the agent from merge to the old version answering (PLAN.md B2, decision T6).

    python tools/rollback_test.py --pr 23 --from-version 2 --to-version 1 --old-prompt-hash <64 hex>

Run it right after the rollback pull request (`live_version = "<old>"`) is merged, as the owner (profile
`rl-operator`; it calls the live endpoint) with a `gh` login that may read this repository's Actions.

1. It finds the run of `terraform.yml` on the merge commit (GitHub API).
2. It calls `{"mode": "info"}` on the endpoint `live` every 2 seconds, each time in a new session that
   it stops again (tools/triage.py does that), until an answer carries the old prompt hash. The first
   such answer is `first_old_version_at`. `info` makes no model call.
3. From the API it takes `merged_at`, the start of the apply job (`approved_at`: the job starts when the
   owner approves) and the start of the `terraform apply` step (`apply_started_at`).

The number of the brief is `first_old_version_at - apply_started_at` (`rollback_seconds`); the record also
holds merge to old version (`merge_to_old_version_seconds`), which is what an operator waits for. The runner
and the laptop are both NTP-synchronised, so the number is accurate to about a second. The record is
`results/rollback/<UTC>.json`; it holds run IDs and times, no account ID.

Exit codes: 0 recorded, 1 the old version never answered within --timeout or the API found no run.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agentcore_client as ac  # noqa: E402
import triage  # noqa: E402

REPO_SLUG = "pdobesh/project47"
PROBE_INTERVAL = 2
APPLY_STEP = "terraform apply"
CLOCK_NOTE = "runner and laptop NTP-synchronised, about 1 s"
HASH = re.compile(r"[0-9a-f]{64}")


class Failure(Exception):
    pass


def parse_time(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def gh_api(path: str, run=subprocess.run) -> dict:
    proc = run(["gh", "api", path], capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise Failure(f"gh api {path.split('?')[0]} failed: {proc.stderr.strip()[:200]}")
    return json.loads(proc.stdout)


def merge_facts(pr: int, api, repo: str = REPO_SLUG) -> dict:
    data = api(f"repos/{repo}/pulls/{pr}")
    if not data.get("merged_at") or not data.get("merge_commit_sha"):
        raise Failure(f"pull request {pr} is not merged")
    return {"merged_at": data["merged_at"], "sha": data["merge_commit_sha"]}


def apply_times(sha: str, api, repo: str = REPO_SLUG) -> dict:
    runs = api(f"repos/{repo}/actions/workflows/terraform.yml/runs?head_sha={sha}&event=push").get("workflow_runs", [])
    if not runs:
        raise Failure("no terraform.yml run on the merge commit yet")
    run = runs[0]
    jobs = api(f"repos/{repo}/actions/runs/{run['id']}/jobs").get("jobs", [])
    job = next((j for j in jobs if j["name"].startswith("apply")), None)
    if job is None or not job.get("started_at"):
        raise Failure("the apply job has not started: the plan showed no change, or the owner has not approved")
    step = next((s for s in job.get("steps", []) if s["name"].startswith(APPLY_STEP) and s.get("started_at")), None)
    if step is None:
        raise Failure("the step `terraform apply` has not started")
    return {"run_id": str(run["id"]), "approved_at": job["started_at"], "apply_started_at": step["started_at"]}


def probe_until_old(probe, old_hash: str, timeout: float, sleep=time.sleep, clock=time.monotonic,
                    now=lambda: datetime.now(timezone.utc)) -> dict:
    """Call `probe()` every PROBE_INTERVAL seconds until its answer has the old prompt hash."""
    deadline, answers, seen = clock() + timeout, 0, []
    while clock() < deadline:
        answer = probe()
        answers += 1
        at = now().strftime("%Y-%m-%dT%H:%M:%SZ")
        if "error" not in answer and answer.get("prompt_hash") not in seen:
            seen.append(answer.get("prompt_hash"))
        if answer.get("prompt_hash") == old_hash:
            return {"first_old_version_at": at, "probes": answers, "prompt_hashes_seen": seen}
        sleep(PROBE_INTERVAL)
    raise Failure(f"the old prompt hash did not answer within {int(timeout)} seconds ({answers} probes)")


def build_record(args, merge: dict, times: dict, found: dict) -> dict:
    first = parse_time(found["first_old_version_at"])
    return {
        "from_version": args.from_version, "to_version": args.to_version, "pr": args.pr, "run_id": times["run_id"],
        "merged_at": merge["merged_at"], "approved_at": times["approved_at"],
        "apply_started_at": times["apply_started_at"], "first_old_version_at": found["first_old_version_at"],
        "rollback_seconds": int((first - parse_time(times["apply_started_at"])).total_seconds()),
        "merge_to_old_version_seconds": int((first - parse_time(merge["merged_at"])).total_seconds()),
        "probe_interval_seconds": PROBE_INTERVAL, "probes": found["probes"], "clock_note": CLOCK_NOTE,
    }


def main(argv=None, api=gh_api, session_factory=ac.session_with_profile, results: Path | None = None,
         sleep=time.sleep, out=print, ledger: Path | None = None) -> int:
    top = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    top.add_argument("--pr", type=int, required=True, help="number of the merged rollback pull request")
    top.add_argument("--from-version", required=True)
    top.add_argument("--to-version", required=True)
    top.add_argument("--old-prompt-hash", required=True, help="prompt hash of the version rolled back to")
    top.add_argument("--runtime-id")
    top.add_argument("--profile", default=ac.DEFAULT_PROFILE)
    top.add_argument("--timeout", type=int, default=900, help="seconds to wait for the old version (default 900)")
    args = top.parse_args(argv)
    try:
        if not HASH.fullmatch(args.old_prompt_hash):
            raise Failure("--old-prompt-hash is a SHA-256 in hex")
        merge = merge_facts(args.pr, api)
        session = session_factory(args.profile)
        arn = ac.runtime_arn(session, ac.runtime_id(args.runtime_id))
        client = session.client("bedrock-agentcore", region_name=ac.REGION)
        counter = iter(range(1, 10_000))
        probe = lambda: triage.one_call(client, arn, {"mode": "info"}, ac.new_run_id(f"rollback-{next(counter)}"),
                                       ledger=ledger)  # noqa: E731
        found = probe_until_old(probe, args.old_prompt_hash, args.timeout, sleep)
        times = apply_times(merge["sha"], api)
        record = build_record(args, merge, times, found)
    except (Failure, ac.ToolError) as error:
        out(f"error: {error}")
        return 1
    folder = results or ac.REPO / "results" / "rollback"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.json"
    path.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    out(f"rollback {record['rollback_seconds']} s after the apply started; merge to old version "
        f"{record['merge_to_old_version_seconds']} s; recorded in {path.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

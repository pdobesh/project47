#!/usr/bin/env python3
"""Measure a rollback of the agent from merge to the old version answering (PLAN.md B2, decision T6).

    python tools/rollback_test.py --pr 23 --from-version 2 --to-version 1 --old-prompt-hash <64 hex>

Start it when the rollback pull request (`live_version = "<old>"`) is merged and its apply waits for the approval,
then approve: it has to be probing when `live` switches. Run it as the owner (profile
`rl-operator`; it calls the live endpoint) with a `gh` login that may read this repository's Actions.

1. It finds the run of `terraform.yml` on the merge commit (GitHub API).
2. It calls `{"mode": "info"}` on the endpoint `live` every 2 seconds, each time in a new session that
   it stops again (tools/triage.py does that), until an answer carries the old prompt hash. The first
   such answer is `first_old_version_at`. `info` makes no model call. A probe that fails is counted, and the
   next one follows.
3. From the API it takes `merged_at`, the start of the apply job (`approved_at`: the job starts when the
   owner approves) and the start of the `terraform apply` step (`apply_started_at`). It asks for five
   minutes, because GitHub may list a step late and the measurement cannot be repeated cheaply.

The number of the brief is `first_old_version_at - apply_started_at` (`rollback_seconds`); the record also
holds merge to old version (`merge_to_old_version_seconds`), which is what an operator waits for. The runner
and the laptop are both NTP-synchronised, to about a second. A probe is a whole session and takes longer than the
2 seconds between two probes, so the old version may have answered earlier, by up to
`seconds_since_previous_answer`. The record is `results/rollback/<UTC>.json`; it holds run IDs and times, no
account ID.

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
API_ATTEMPTS, API_PAUSE_S = 20, 15
APPLY_STEP = "terraform apply"
CLOCK_NOTE = "runner and laptop NTP-synchronised, about 1 s"
HASH = re.compile(r"[0-9a-f]{64}")


class Failure(Exception):
    pass


def parse_time(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def gh_api(path: str, run=subprocess.run) -> dict:
    proc = run(["gh", "api", path], capture_output=True, encoding="utf-8", check=False)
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


def wait_for_apply_times(sha: str, api, sleep) -> dict:
    """The old version has answered, so the apply has started: ask until GitHub says when."""
    for attempt in range(1, API_ATTEMPTS + 1):
        try:
            return apply_times(sha, api)
        except Failure:
            if attempt == API_ATTEMPTS:
                raise
        sleep(API_PAUSE_S)
    raise AssertionError("not reached")


def probe_until_old(probe, old_hash: str, timeout: float, sleep=time.sleep, clock=time.monotonic,
                    now=lambda: datetime.now(timezone.utc), out=lambda _: None) -> dict:
    """Call `probe()` every PROBE_INTERVAL seconds until its answer has the old prompt hash."""
    deadline, answers, failed, seen, before = clock() + timeout, 0, 0, [], None
    while clock() < deadline:
        try:
            answer = probe()
        except Exception as error:  # noqa: BLE001 - one lost request must not end the measurement
            code = str(error) if isinstance(error, ac.ToolError) else ac.aws_error(error)
            if not code:
                raise
            failed += 1
            out(f"a probe failed: {code}")
            sleep(PROBE_INTERVAL)
            continue
        answers += 1
        at, answered = now().strftime("%Y-%m-%dT%H:%M:%SZ"), answer.get("prompt_hash")
        if "error" not in answer and answered not in seen:
            seen.append(answered)
            out(f"{at} first answer with the prompt hash {str(answered)[:8]}")
        if answered == old_hash:
            return {"first_old_version_at": at, "previous_answer_at": before, "probes": answers,
                    "failed_probes": failed, "prompt_hashes_seen": seen}
        before = at
        sleep(PROBE_INTERVAL)
    raise Failure(f"the old prompt hash did not answer within {int(timeout)} seconds "
                  f"({answers} probes, {failed} more failed)")


def build_record(args, merge: dict, times: dict, found: dict) -> dict:
    first = parse_time(found["first_old_version_at"])
    before = found["previous_answer_at"]
    return {
        "from_version": args.from_version, "to_version": args.to_version, "pr": args.pr, "run_id": times["run_id"],
        "merged_at": merge["merged_at"], "approved_at": times["approved_at"],
        "apply_started_at": times["apply_started_at"], "first_old_version_at": found["first_old_version_at"],
        "rollback_seconds": int((first - parse_time(times["apply_started_at"])).total_seconds()),
        "merge_to_old_version_seconds": int((first - parse_time(merge["merged_at"])).total_seconds()),
        "seconds_since_previous_answer": int((first - parse_time(before)).total_seconds()) if before else None,
        "probe_interval_seconds": PROBE_INTERVAL, "probes": found["probes"], "failed_probes": found["failed_probes"],
        "clock_note": CLOCK_NOTE,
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
        out("probing: approve the apply now")
        found = probe_until_old(probe, args.old_prompt_hash, args.timeout, sleep, out=out)
        times = wait_for_apply_times(merge["sha"], api, sleep)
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

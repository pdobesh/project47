#!/usr/bin/env python3
"""Fill the trace_id that a live run could not record, from the spans in CloudWatch Logs.

    python tools/fill_trace_ids.py --dry-run            say what would be filled, write nothing
    python tools/fill_trace_ids.py [<run id> ...]       all live runs without a trace ID, or these
    python tools/fill_trace_ids.py --results <folder>   the results/ of another checkout

tools/drill.py takes the trace ID from the headers of the answer of invoke_agent_runtime, and on the live
runs there was none. The spans of the run are in the log group aws/spans, each with `session.id`, and
results/agent/sessions.jsonl says which session a run had. A run is filled only if the spans of its sessions
name exactly one trace. The drill.json then also gets `trace_id_source`, so that nobody takes the ID for one
that the call returned.

It reads CloudWatch Logs (logs:FilterLogEvents, the profile `default`), calls no model and changes nothing in
AWS. Spans arrive some minutes after a run.

Exit codes: 0 every run asked for has a trace ID, 1 at least one could not be filled.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agentcore_client as ac  # noqa: E402
import cost_report  # noqa: E402

LOG_GROUP = "aws/spans"
# The search starts this long before the session and ends this long after its stop.
BEFORE_S, AFTER_S = 60, 600


def milliseconds(at: str) -> int:
    return int(cost_report.when(at).replace(tzinfo=timezone.utc).timestamp() * 1000)


def trace_ids(logs, session: cost_report.Session) -> set[str]:
    """The trace IDs of the spans whose `session.id` is this session."""
    found: set[str] = set()
    query = {"logGroupName": LOG_GROUP, "filterPattern": f'"{session.session_id}"',
             "startTime": milliseconds(session.started) - BEFORE_S * 1000,
             "endTime": milliseconds(session.stopped or session.started) + AFTER_S * 1000}
    while True:
        page = logs.filter_log_events(**query)
        for event in page["events"]:
            try:
                span = json.loads(event["message"])
                if span["attributes"]["session.id"] != session.session_id:
                    continue
                trace = span["traceId"]
            except (KeyError, TypeError, ValueError):
                continue
            if cost_report.TRACE.fullmatch(str(trace)):
                found.add(trace)
        if not page.get("nextToken"):
            return found
        query["nextToken"] = page["nextToken"]


def session_for(profile: str):
    import boto3

    return boto3.Session(profile_name=profile, region_name=ac.REGION)


def main(argv: list[str] | None = None, session_factory=session_for, results: Path = ac.REPO / "results",
         out=print) -> int:
    top = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    top.add_argument("run_ids", nargs="*", help="folders of results/agent/ (default: every live run)")
    top.add_argument("--results", type=Path, default=results, help="the results/ folder to work on")
    top.add_argument("--profile", default="default", help="AWS profile that may read CloudWatch Logs (default: default)")
    top.add_argument("--dry-run", action="store_true", help="write nothing")
    args = top.parse_args(argv)
    agent = args.results / "agent"
    problems: list[str] = []
    sessions = cost_report.read_ledger(agent / "sessions.jsonl", problems)
    run_ids = args.run_ids or sorted(path.parent.name for path in agent.glob(f"*/{cost_report.DRILL}"))
    if not run_ids:
        out("no live run: nothing to fill")
    logs, failed = None, bool(problems)
    for problem in problems:
        out(problem)
    for run_id in run_ids:
        path = agent / run_id / cost_report.DRILL
        drill = cost_report.read_json(path, problems := [])
        if drill is None or "trace_id" not in drill:
            out(problems[0] if problems else f"{run_id}/{cost_report.DRILL}: has no key trace_id")
            failed = True
            continue
        if drill["trace_id"] is not None:
            out(f"{run_id}: has a trace ID already")
            continue
        mine = [session for session in sessions if session.run_id == run_id]
        if not mine:
            out(f"{run_id}: not filled, its session is not in sessions.jsonl")
            failed = True
            continue
        try:
            logs = logs or session_factory(args.profile).client("logs", region_name=ac.REGION)
            found = set().union(*(trace_ids(logs, session) for session in mine))
        except Exception as error:  # noqa: BLE001 - an AWS error is reported by its code, anything else is a bug
            if not (code := ac.aws_error(error)):
                raise
            out(f"error: cannot read {LOG_GROUP}: {code}")
            return 1
        if len(found) != 1:
            out(f"{run_id}: not filled, the spans of its session name {len(found)} traces")
            failed = True
            continue
        trace = found.pop()
        if not args.dry_run:
            drill |= {"trace_id": trace, "trace_id_source": cost_report.FILLED_LATER}
            text = json.dumps(drill, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
            path.write_text(text, encoding="utf-8", newline="\n")
        verb = "would be filled" if args.dry_run else "filled"
        out(f"{run_id}: trace_id {trace} {verb} later, from the spans in {LOG_GROUP} (the call returned none)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

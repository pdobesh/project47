#!/usr/bin/env python3
"""Call the triage agent on the live endpoint, as the owner (PLAN.md step 12, decisions T7, T8, K1, K2).

    python tools/triage.py --alert NodeFilesystemAlmostFull   # one triage run; writes results/agent/<run id>/
    python tools/triage.py --alert BackupTooOld --submit      # and send its proposal to approval (project48)
    python tools/triage.py --info                             # release data of the live version, no model call
    python tools/triage.py --selfcheck                        # rows 17 to 22 of the Brief 6 matrix as rl-agent

The alert is one of gateway/alert_rules.sample.yaml. For any other name, a drill's for example, the agent
finds no runbook. A run on the fault of a drill: tools/drill.py.

Owner only: profile `rl-operator` (never Claude, CLAUDE.md). Needs the runtime ID: --runtime-id or
RL_RUNTIME_ID, from `terraform output runtime_id` in infra-agent/. Every call is one session
(`rl-triage-<run id>-<uuid4 hex>`); the session goes into the ledger results/agent/sessions.jsonl before
the call and is stopped in `finally`, so an idle session never bills until its timeout (T8).

The tool does not look at the kill switch: the switch must be tested on the real path, and the agent
answers `agent disabled` itself when the live tool refuses (K1). It calls the endpoint `live` only; the
endpoint `DEFAULT` follows the newest version and the operator may not use it (T7). `--endpoint DEFAULT`
exists for the one test that expects `AccessDenied`.

What is saved and printed goes through the redaction of agent.record (account IDs, gateway suffixes,
request IDs, secrets).

Exit codes: 0 the run answered, 1 the agent or the request refused or the answer was an error body,
2 an AWS error.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agentcore_client as ac  # noqa: E402
from agentcore_client import ToolError  # noqa: E402

RESULTS = ac.REPO / "results"


def one_call(client, arn: str, payload: dict, run_id: str, endpoint: str = ac.ENDPOINT,
             ledger: Path | None = None) -> dict:
    """One session: ledger line, the call, and the stop in `finally`."""
    sid = ac.session_id(run_id)
    if endpoint != ac.ENDPOINT:
        # The one call that is meant to be refused (T7): no session can exist, so nothing goes into the ledger.
        return ac.invoke(client, arn, payload, sid, endpoint)
    ac.ledger_add({"event": "started", "session_id": sid, "run_id": run_id, "endpoint": endpoint,
                   "mode": payload.get("mode"), "at": ac.utc_now()}, ledger)
    try:
        return ac.invoke(client, arn, payload, sid, endpoint)
    finally:
        if not ac.stop_and_record(client, arn, sid, endpoint, ledger):
            print(f"warning: session {sid} is not stopped; run tools/stop_sessions.py", file=sys.stderr)


def summary(response: dict) -> dict:
    from agent import record

    meta = record.parts(response)["meta.json"]
    return record.masked(meta)  # type: ignore[return-value]


def main(argv: list[str] | None = None, session_factory=ac.session_with_profile, results: Path = RESULTS,
         ledger: Path | None = None, out=print) -> int:
    top = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    what = top.add_mutually_exclusive_group(required=True)
    what.add_argument("--alert", help="an alert with a runbook, for example NodeFilesystemAlmostFull")
    what.add_argument("--info", action="store_true", help="release data of the live version")
    what.add_argument("--selfcheck", action="store_true", help="matrix rows 17 to 22 as rl-agent")
    top.add_argument("--submit", action="store_true",
                     help="with --alert: send a checked proposal to the approval workflow; a human decides")
    top.add_argument("--runtime-id", help="rl_agent-<10 characters> (or RL_RUNTIME_ID)")
    top.add_argument("--profile", default=ac.DEFAULT_PROFILE, help=f"AWS profile (default {ac.DEFAULT_PROFILE})")
    top.add_argument("--endpoint", default=ac.ENDPOINT, choices=[ac.ENDPOINT, "DEFAULT"],
                     help="DEFAULT only for the test that expects AccessDenied (T7)")
    top.add_argument("--run-id", help="name of results/agent/<run id>/ (default: UTC time and the alert)")
    args = top.parse_args(argv)
    if args.submit and not args.alert:
        top.error("--submit needs --alert")

    try:
        rt_id = ac.runtime_id(args.runtime_id)
        session = session_factory(args.profile)
        arn = ac.runtime_arn(session, rt_id)
        client = session.client("bedrock-agentcore", region_name=ac.REGION)
        label = args.alert or ("info" if args.info else "selfcheck")
        run_id = args.run_id or ac.new_run_id(label)
        payload = ({"mode": "triage", "alert": args.alert} if args.alert
                   else {"mode": "info"} if args.info else {"mode": "selfcheck"})
        if args.submit:
            payload["submit"] = True
        try:
            response = one_call(client, arn, payload, run_id, args.endpoint, ledger)
        except ToolError:
            raise
        except Exception as error:  # noqa: BLE001 - an AWS error is reported by its code, anything else is a bug
            code = ac.aws_error(error)
            if not code:
                raise
            out(f"AWS error: {code}")
            return 2
    except ToolError as error:
        out(f"error: {error}")
        return 1

    from agent import record

    if "error" in response:
        out(json.dumps(record.masked(response), sort_keys=True))
        return 1
    if args.alert:
        folder = record.write(response, results / "agent", run_id)
        out(json.dumps(summary(response), sort_keys=True))
        out(f"recorded in {folder.relative_to(results.parent) if folder.is_relative_to(results.parent) else folder}")
    elif args.info:
        out(json.dumps(record.masked(response), indent=2, sort_keys=True))
    else:
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        path = results / "gateway" / f"matrix-{day}-rl-agent.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record.masked(response), indent=2, sort_keys=True) + "\n", encoding="utf-8")
        out(f"wrote {path.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

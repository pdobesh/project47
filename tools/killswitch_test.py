#!/usr/bin/env python3
"""Measure the kill switch on the real path (PLAN.md B5, decision K1).

    python tools/killswitch_test.py --runtime-id rl_agent-<10 characters> [--off-after 20] [--max-runs 8]

Owner only (profile `rl-operator`; the runs spend Bedrock tokens, and no node has to be on). It starts triage
runs back to back (tools/triage.py). After --off-after seconds a second thread switches the agent off
(tools/agent_switch.py, parameter /rl/agent/enabled) and records when the write was read back. The
test ends at the first run whose answer carries the reason `agent_disabled` (a tool answered `agent
disabled`). Then it switches on again, waits until the live tool has forgotten the old value, and runs once
more to confirm a normal answer. Switching on happens in `finally`, with several attempts. If they all fail,
the last lines say that the agent is still off.

The resolution is one run length plus the live tool's cache of up to 10 seconds (K1): a run that started
before the switch sees it at its next tool call. The record says so. `results/killswitch/<UTC>.json`
holds times, run IDs and reasons, no account ID.

A call that fails is a run with the reason `error:<code>`, so it does not take the times measured before it away.

Exit codes: 0 recorded and the agent answers normally after `on`, 1 no run was refused within --max-runs, `off`
or `on` failed, or the confirming run was refused or got no answer.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agentcore_client as ac  # noqa: E402
import kill_switch  # noqa: E402
import triage  # noqa: E402

PROFILE_NOTE = "resolution: one run length plus the live tool's cache of up to 10 s (K1)"
ON_ATTEMPTS, ON_PAUSE_S = 5, 5


def stamp(now=lambda: datetime.now(timezone.utc)) -> str:
    return now().strftime("%Y-%m-%dT%H:%M:%SZ")


def seconds(start: str, end: str) -> int:
    parse = lambda value: datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)  # noqa: E731
    return int((parse(end) - parse(start)).total_seconds())


def reason_of(response: dict) -> str | None:
    if "error" in response:
        from agent import record

        return record.masked(f"error:{response['error']}")  # type: ignore[return-value]
    return triage.summary(response).get("reason")


def run_once(call, alert: str, n: int) -> dict:
    started = stamp()
    try:
        reason = reason_of(call({"mode": "triage", "alert": alert}, ac.new_run_id(f"killswitch-{n}")))
    except Exception as error:  # noqa: BLE001 - an AWS error is a result, anything else is a bug
        code = str(error) if isinstance(error, ac.ToolError) else ac.aws_error(error)
        if not code:
            raise
        reason = f"error:{code}"
    return {"run": n, "started_at": started, "ended_at": stamp(), "reason": reason}


def switch(action: str, session) -> int:
    """kill_switch.switch without its output. It raises when the connection is lost; here that is code 2 too."""
    try:
        return kill_switch.switch(action, session, lambda *_: None)
    except Exception as error:  # noqa: BLE001 - as above
        if not ac.aws_error(error):
            raise
        return 2


def switch_on(session, out, sleep) -> int:
    """Switch the agent on, and say how that ended. A second Ctrl+C is one more reason to try again."""
    code = 2
    for attempt in range(ON_ATTEMPTS):
        try:
            if attempt:
                sleep(ON_PAUSE_S)
            code = switch("on", session)
        except KeyboardInterrupt:
            continue
        if code == 0:
            out("the agent is switched on again")
            return 0
    out(f"THE AGENT IS STILL OFF, `on` failed {ON_ATTEMPTS} times: run tools/agent_switch.py on, then status")
    return code


def main(argv=None, session_factory=ac.session_with_profile, results: Path | None = None, out=print,
         sleep=time.sleep, ledger: Path | None = None) -> int:
    top = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    top.add_argument("--alert", default="NodeFilesystemAlmostFull", help="an alert with a runbook")
    top.add_argument("--off-after", type=float, default=20, help="seconds after the first run starts")
    top.add_argument("--max-runs", type=int, default=8)
    top.add_argument("--runtime-id")
    top.add_argument("--profile", default=ac.DEFAULT_PROFILE)
    args = top.parse_args(argv)
    try:
        session = session_factory(args.profile)
        arn = ac.runtime_arn(session, ac.runtime_id(args.runtime_id))
    except ac.ToolError as error:
        out(f"error: {error}")
        return 1
    client = session.client("bedrock-agentcore", region_name=ac.REGION)
    call = lambda payload, run_id: triage.one_call(client, arn, payload, run_id, ledger=ledger)  # noqa: E731

    record: dict = {"alert": args.alert, "runs": [], "note": PROFILE_NOTE}
    off: dict = {}

    stop = threading.Event()

    def switch_off() -> None:
        if stop.wait(args.off_after):  # the runs ended first: never write `off` after the test is over
            return
        off["started_at"] = stamp()
        code = switch("off", session)
        if code == 0:
            off["confirmed_at"] = stamp()
        off["code"] = code

    thread = threading.Thread(target=switch_off, daemon=True)
    refused = None
    try:
        thread.start()
        for n in range(1, args.max_runs + 1):
            run = run_once(call, args.alert, n)
            record["runs"].append(run)
            out(f"run {n}: {run['reason']}")
            if run["reason"] == "agent_disabled" and off.get("confirmed_at"):
                refused = run
                break
            if off.get("code"):
                out(f"`off` failed with code {off['code']}: there is nothing to measure")
                break
    finally:
        stop.set()
        try:
            thread.join(timeout=60)
        finally:
            record["switch_on_code"] = switch_on(session, out, sleep)
    sleep(kill_switch.CACHE_SECONDS + 2)  # until then the live tool may still answer with the old value
    confirm = run_once(call, args.alert, len(record["runs"]) + 1)
    record["confirm_run"] = confirm
    record["off"] = off
    record["first_refused_run"] = refused
    if refused:
        record["off_confirmed_to_refusal_seconds"] = seconds(off["confirmed_at"], refused["ended_at"])
    folder = results or ac.REPO / "results" / "killswitch"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.json"
    path.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    out(f"recorded in {path.name}")
    if refused is None:
        out("no run was refused: the agent did not stop within the runs of this test")
        return 1
    if confirm["reason"] == "agent_disabled" or record["switch_on_code"] != 0:
        out("the agent still refuses after `on`: check the parameter with tools/agent_switch.py status")
        return 1
    if str(confirm["reason"]).startswith("error:"):
        out(f"the confirming run got no answer ({confirm['reason']}): the switch is on, call the agent once by hand")
        return 1
    out(f"off to first refused run: {record['off_confirmed_to_refusal_seconds']} s ({PROFILE_NOTE})")
    return 0


if __name__ == "__main__":
    sys.exit(main())

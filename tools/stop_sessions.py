#!/usr/bin/env python3
"""Stop every runtime session of the ledger that is not marked stopped (PLAN.md decision T8, step B7).

    python tools/stop_sessions.py [--runtime-id rl_agent-XXXXXXXXXX]

Owner only (profile `rl-operator`). The ledger results/agent/sessions.jsonl is the proof for "no session
is running": triage.py writes a `started` line before a call and a `stopped` line after the stop. This
tool stops the rest. A session that the service no longer knows (it ended by its idle timeout) counts as
stopped. Exit code: 0 when nothing is left open, 1 when a stop failed.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agentcore_client as ac  # noqa: E402
from agentcore_client import ToolError  # noqa: E402


def main(argv: list[str] | None = None, session_factory=ac.session_with_profile, ledger: Path | None = None,
         out=print) -> int:
    top = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    top.add_argument("--runtime-id", help="rl_agent-<10 characters> (or RL_RUNTIME_ID)")
    top.add_argument("--profile", default=ac.DEFAULT_PROFILE)
    args = top.parse_args(argv)
    open_sessions = ac.ledger_open(ledger)
    if not open_sessions:
        out("no open session in the ledger")
        return 0
    try:
        rt_id = ac.runtime_id(args.runtime_id)
        session = session_factory(args.profile)
        arn = ac.runtime_arn(session, rt_id)
        client = session.client("bedrock-agentcore", region_name=ac.REGION)
    except ToolError as error:
        out(f"error: {error}")
        return 1
    failed = 0
    for entry in open_sessions:
        if ac.stop_and_record(client, arn, entry["session_id"], entry.get("endpoint", ac.ENDPOINT), ledger):
            out(f"stopped {entry['session_id']}")
        else:
            failed += 1
            out(f"could not stop {entry['session_id']}")
    out(f"{len(open_sessions) - failed} stopped, {failed} still open")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

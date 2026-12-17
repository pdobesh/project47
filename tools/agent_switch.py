#!/usr/bin/env python3
"""The kill switch of the agent, as the owner (PLAN.md decision K1, brief step 10). Replaces
tools/kill_switch.py for Brief 7: the same parameter /rl/agent/enabled, written with the profile
`rl-operator` (decision K2).

    python tools/agent_switch.py status
    python tools/agent_switch.py off      # the live tool refuses every call within about 10 seconds
    python tools/agent_switch.py on

Owner only. The live tool reads the parameter on every call, keeps it at most 10 seconds, and treats any
read error as off; the agent maps the answer `agent disabled` to an escalate with reason
`agent_disabled`. The exit codes and the read-back are those of tools/kill_switch.py.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kill_switch  # noqa: E402

PROFILE = "rl-operator"


def main(argv: list[str] | None = None, session_factory=None) -> int:
    top = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    top.add_argument("action", choices=["status", "on", "off"])
    top.add_argument("--profile", default=PROFILE, help=f"AWS profile (default {PROFILE})")
    args = top.parse_args(argv)
    if session_factory is None:
        import boto3

        session_factory = boto3.Session
    return kill_switch.switch(args.action, session_factory(profile_name=args.profile))


if __name__ == "__main__":
    sys.exit(main())

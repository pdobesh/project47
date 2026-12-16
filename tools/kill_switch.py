"""Show, stop or restart the live tool with its kill switch (decision K1, brief step 10). Owner only for
on and off: they write the SSM parameter /rl/agent/enabled as rl-apply, the one role that may.

    python tools/kill_switch.py status --profile default    # read it; any identity that may read it
    python tools/kill_switch.py off                         # owner: stop the live tool (as rl-apply)
    python tools/kill_switch.py on                          # owner: let it work again

`off` writes "false" and `on` writes "true"; the parameter accepts nothing else. After a write the
script reads the value back and prints it with the parameter's version. The live function keeps a
value it has read for at most 10 seconds, so a change reaches it within 10 seconds; it treats any
value but "true", and any read error, as off. Terraform created the parameter as "true" and never
resets it (infra/live.tf), so an apply does not undo `off`.

Exit code: 0 when the value is what was asked (or, for status, when it could be read), 1 when a
write read back another value, 2 on an AWS error. The profile comes from --profile (default
rl-apply), never from the environment. Uses boto3: on Windows, JSON arguments to the aws command
break in PowerShell.
"""

from __future__ import annotations

import argparse
import sys

PARAMETER = "/rl/agent/enabled"
REGION = "eu-north-1"
DEFAULT_PROFILE = "rl-apply"
VALUES = {"on": "true", "off": "false"}
CACHE_SECONDS = 10  # gateway.functions.live.handler.KILL_SWITCH_SECONDS


def switch(action: str, session, log=print) -> int:
    ssm = session.client("ssm", region_name=REGION)
    try:
        if action in VALUES:
            ssm.put_parameter(Name=PARAMETER, Value=VALUES[action], Type="String", Overwrite=True)
        parameter = ssm.get_parameter(Name=PARAMETER)["Parameter"]
    except Exception as exc:  # noqa: BLE001 - an AWS error is reported, anything else is a bug
        response = getattr(exc, "response", None)
        if not isinstance(response, dict) or not isinstance(response.get("Error"), dict):
            raise
        log(f"{action}: {PARAMETER}: {response['Error'].get('Code', 'error')}")
        return 2
    value = parameter["Value"]
    state = "on" if value == "true" else "off"
    log(f"{PARAMETER} = {value} (version {parameter['Version']}): the live tool is {state}")
    if action in VALUES:
        if value != VALUES[action]:
            log(f"{action}: the value read back is {value!r}, not {VALUES[action]!r}")
            return 1
        log(f"The live function sees it within {CACHE_SECONDS} seconds.")
    return 0


def main(argv: list[str] | None = None, session_factory=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=["status", "on", "off"])
    parser.add_argument("--profile", default=DEFAULT_PROFILE, help=f"AWS profile (default {DEFAULT_PROFILE})")
    args = parser.parse_args(argv)
    if session_factory is None:
        import boto3

        session_factory = boto3.Session
    return switch(args.action, session_factory(profile_name=args.profile))


if __name__ == "__main__":
    sys.exit(main())

"""Call the live tool function directly and record what it answers for the kill switch (Brief 6 B7, K1).

    python tools/killswitch_probe.py --expect disabled --profile tf-admin --save   # after kill_switch.py off
    python tools/killswitch_probe.py --expect enabled  --profile tf-admin --save   # after kill_switch.py on

Owner only. No AWS identity of the lab can reach the live tool today: only rl-agent may call the live
gateway, and rl-agent has no runtime until Brief 7. So this probe invokes the function rl-tool-live
itself, with the tool name in the client context exactly where the gateway puts it, and needs an identity
that may invoke it (the owner's admin profile). It does not show the gateway, IAM or Cedar; the Brief 7
test tools/killswitch_test.py does, through the runtime.

The probe first reads /rl/agent/enabled and refuses to call unless the value is the one --expect needs.
The function keeps a value it read for up to 10 seconds, so the probe waits until 11 seconds after the
parameter last changed, and reads it again: if it changed meanwhile, nothing is called. Then:

  --expect disabled   calls get_runbook, then get_evidence; each must answer
                      {"error": "agent disabled", "retryable": false}. get_evidence is called only after
                      get_runbook was refused, so a function that is still on never sends a command to
                      the lab node
  --expect enabled    calls get_runbook only (get_evidence would send a command to the lab node); it must
                      answer a result with an evidence ID

The report keeps the answers' error bodies, or the evidence ID, the truncated flag and the length of a
result, never its text. Masked, in results/gateway/killswitch-<date>-<expect>.json with --save.

Exit code 0 when every answer is as expected, 1 when one is not or the parameter has the wrong value,
2 on an AWS error. The profile comes from --profile only. Uses boto3: on Windows, JSON arguments to the
aws command break in PowerShell.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import sys
import time
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))  # run as a script: python tools/killswitch_probe.py

from agent import mcp_client  # noqa: E402
from gateway.functions.tool_input import SEPARATOR, TOOL_NAME_KEY  # noqa: E402

REGION = "eu-north-1"
FUNCTION = "rl-tool-live"
TARGET = "live"
PARAMETER = "/rl/agent/enabled"
CACHE_SECONDS = 10  # gateway.functions.live.handler.KILL_SWITCH_SECONDS
WAIT_SECONDS = CACHE_SECONDS + 1
DISABLED = {"error": "agent disabled", "retryable": False}
ALERT = mcp_client.SMOKE_ARGUMENTS["alert"]
CALLS = {
    "disabled": (  # the runbook first: get_evidence is called only after it was refused
        ("get_runbook", {"source": "live", "alert": ALERT}),
        ("get_evidence", {"source": "live", "profile": "node_disk"}),
    ),
    "enabled": (("get_runbook", {"source": "live", "alert": ALERT}),),
}
VALUE = {"disabled": "false", "enabled": "true"}


class AwsError(Exception):
    """An AWS error response; anything else is a bug and is raised as it is."""


def call(function, **kwargs) -> Any:
    try:
        return function(**kwargs)
    except Exception as exc:  # noqa: BLE001 - only an AWS error is turned into AwsError
        response = getattr(exc, "response", None)
        if not isinstance(response, dict) or not isinstance(response.get("Error"), dict):
            raise
        raise AwsError(response["Error"].get("Code", "error")) from exc


def client_context(tool: str) -> str:
    """The client context the gateway passes to a Lambda target: the full tool name under custom."""
    payload = {"custom": {TOOL_NAME_KEY: f"{TARGET}{SEPARATOR}{tool}"}}
    return base64.b64encode(json.dumps(payload).encode()).decode()


def summarize(answer: Any) -> dict:
    """What may go into Git: an error body as it is, of a result only its ID, flag and length."""
    if isinstance(answer, dict) and set(answer) == {"error", "retryable"}:
        return answer
    if isinstance(answer, dict) and {"text", "evidence_id", "truncated"} <= set(answer):
        return {"evidence_id": answer["evidence_id"], "truncated": answer["truncated"], "chars": len(answer["text"])}
    return {"unexpected": type(answer).__name__}


def as_expected(expect: str, answer: Any) -> bool:
    if expect == "disabled":
        return answer == DISABLED
    return isinstance(answer, dict) and isinstance(answer.get("evidence_id"), str) and "error" not in answer


def run(session, expect: str, log=print, sleep=time.sleep, now=None) -> dict:
    now = now or (lambda: dt.datetime.now(dt.timezone.utc))
    identity = call(session.client("sts", region_name=REGION).get_caller_identity)
    ssm = session.client("ssm", region_name=REGION)
    parameter = call(ssm.get_parameter, Name=PARAMETER)["Parameter"]
    report: dict = {
        "check": "Kill switch: the live tool function called directly, not through the gateway (Brief 6 B7, K1)",
        "date": now().date().isoformat(),
        "expect": expect,
        "caller": identity["Arn"],
        "function": FUNCTION,
        "parameter": {"name": PARAMETER, "value": parameter["Value"], "version": parameter["Version"],
                      "last_modified": parameter["LastModifiedDate"].isoformat()},
        "calls": [],
    }
    if parameter["Value"] != VALUE[expect]:
        log(f"{PARAMETER} is {parameter['Value']!r}, not {VALUE[expect]!r}: switch it first (tools/kill_switch.py)")
        report["summary"] = {"calls": 0, "as_expected": 0, "refused": "parameter has the wrong value"}
        return report
    waited = WAIT_SECONDS - (now() - parameter["LastModifiedDate"]).total_seconds()
    if waited > 0:
        log(f"waiting {waited:.0f} s: the function may still hold the old value")
        sleep(waited)
    report["waited_seconds"] = max(0, round(waited, 1))
    again = call(ssm.get_parameter, Name=PARAMETER)["Parameter"]
    if (again["Value"], again["Version"]) != (parameter["Value"], parameter["Version"]):
        log(f"{PARAMETER} changed while waiting (now {again['Value']!r}, version {again['Version']}): run again")
        report["summary"] = {"calls": 0, "as_expected": 0, "refused": "parameter changed while waiting"}
        return report
    lam = session.client("lambda", region_name=REGION)
    for tool, arguments in CALLS[expect]:
        if report["calls"] and not report["calls"][-1]["as_expected"]:
            # Switched off, the runbook was not refused: the function may be on, so get_evidence could
            # send a command to the lab node. It is not called.
            report["calls"].append({"tool": tool, "arguments": arguments, "skipped": "the call before was not as expected",
                                    "as_expected": False})
            log(f"{tool:13} not called: the call before was not as expected")
            continue
        start = time.monotonic()
        response = call(lam.invoke, FunctionName=FUNCTION, InvocationType="RequestResponse",
                        ClientContext=client_context(tool), Payload=json.dumps(arguments).encode())
        elapsed = round((time.monotonic() - start) * 1000)
        raw = response["Payload"].read()
        answer = json.loads(raw) if raw else None
        entry = {"tool": tool, "arguments": arguments, "status": response.get("StatusCode"),
                 "function_error": response.get("FunctionError"), "answer": summarize(answer), "ms": elapsed}
        entry["as_expected"] = entry["function_error"] is None and as_expected(expect, answer)
        report["calls"].append(entry)
        log(f"{tool:13} {json.dumps(entry['answer'])} ({elapsed} ms) {'as expected' if entry['as_expected'] else 'NOT as expected'}")
    report["summary"] = {"calls": len(report["calls"]), "as_expected": sum(c["as_expected"] for c in report["calls"])}
    return report


def mask_tree(value: Any) -> Any:
    if isinstance(value, str):
        return mcp_client.mask(value)
    if isinstance(value, list):
        return [mask_tree(item) for item in value]
    if isinstance(value, dict):
        return {key: mask_tree(item) for key, item in value.items()}
    return value


def save(report: dict, results: Path = mcp_client.RESULTS) -> Path:
    results.mkdir(parents=True, exist_ok=True)
    path = results / f"killswitch-{report['date']}-{report['expect']}.json"
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    return path


def main(argv: list[str] | None = None, session_factory=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--expect", choices=sorted(CALLS), required=True)
    parser.add_argument("--profile", required=True, help="an identity that may invoke rl-tool-live (owner)")
    parser.add_argument("--save", action="store_true", help="write the masked report to results/gateway/")
    args = parser.parse_args(argv)
    if session_factory is None:
        import boto3

        session_factory = boto3.Session
    try:
        report = mask_tree(run(session_factory(profile_name=args.profile, region_name=REGION), args.expect))
    except AwsError as exc:
        print(f"AWS error: {exc}")
        return 2
    summary = report["summary"]
    print(f"{args.expect}: {summary['as_expected']} of {summary['calls']} answers as expected")
    if args.save and summary["calls"]:
        print(f"saved {save(report).relative_to(REPO).as_posix()}")
    return 0 if summary["calls"] and summary["as_expected"] == summary["calls"] else 1


if __name__ == "__main__":
    sys.exit(main())

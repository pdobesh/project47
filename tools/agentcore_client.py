"""What tools/triage.py, drill.py, stop_sessions.py, rollback_test.py and killswitch_test.py share (PLAN.md,
T7, T8 and K2): calling the agent runtime as `rl-operator`, one session per call, and the ledger of the
sessions.

The operator may call `InvokeAgentRuntime` and `StopRuntimeSession` on the runtime ARN and on the endpoint
`live` only (T7). The runtime ARN is built from the account of the profile and the runtime ID
(`terraform output runtime_id` in `infra-agent/`): no ARN and no account ID is written to a file. Anything
a tool prints or saves goes through `agent.mcp_client.mask` first.

Session IDs are `rl-triage-<run id>-<uuid4 hex>`, more than 33 characters, one per call. The ledger
`results/agent/sessions.jsonl` has one JSON line per event: `started`, then `stopped`. A session with no
`stopped` line is still to be stopped by tools/stop_sessions.py (B7 of the plan). It holds session IDs and
times only, nothing from the account.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
REGION = "eu-north-1"
DEFAULT_PROFILE = "rl-operator"
ENDPOINT = "live"
RUNTIME_ID = re.compile(r"rl_agent-[A-Za-z0-9]{10}")
RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,40}")
# In a trace header: X-Ray writes `Root=1-<8>-<24 hex digits>;...`, W3C `00-<32 hex digits>-<span>-01`.
TRACE_ID = re.compile(r"\b(?:1-([0-9a-f]{8})-([0-9a-f]{24})|([0-9a-f]{32}))\b")
LEDGER = REPO / "results" / "agent" / "sessions.jsonl"
# A run may take 90 s (agent.limits), then the last model call its own read timeout of 60 s, then the
# export of the spans.
READ_TIMEOUT_S = 180


class ToolError(Exception):
    """An expected failure; the message holds no secret."""


class Answer(dict):
    """The JSON body of an answer, and beside it the trace ID of the call: 32 hex digits as in `aws/spans`,
    or None if the service sent none. To a caller that does not ask for the ID it is a plain dict."""

    trace_id: str | None = None


def aws_error(error: BaseException) -> str | None:
    """What to call an AWS error: its code, or its class name if no answer came. On a timeout or a dropped
    connection botocore sets `response` to None. None for any other error: that is a bug, not AWS."""
    response = getattr(error, "response", None)
    code = response.get("Error", {}).get("Code") if isinstance(response, dict) else None
    return code or (type(error).__name__ if type(error).__module__ == "botocore.exceptions" else None)


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def runtime_id(value: str | None, env=os.environ) -> str:
    value = value or env.get("RL_RUNTIME_ID", "")
    if not RUNTIME_ID.fullmatch(value):
        raise ToolError("the runtime ID is rl_agent-<10 characters>: pass --runtime-id or set RL_RUNTIME_ID "
                        "(`terraform output runtime_id` in infra-agent/)")
    return value


def runtime_arn(session, rt_id: str) -> str:
    """The ARN of the runtime, with the account of the profile."""
    account = session.client("sts", region_name=REGION).get_caller_identity()["Account"]
    return f"arn:aws:bedrock-agentcore:{REGION}:{account}:runtime/{rt_id}"


def session_id(run_id: str) -> str:
    if not RUN_ID.fullmatch(run_id):
        raise ToolError("the run ID has letters, digits, `_`, `.` and `-` only, up to 41 characters")
    result = f"rl-triage-{run_id}-{uuid.uuid4().hex}"
    assert len(result) > 33
    return result


def new_run_id(label: str, now: datetime | None = None) -> str:
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{re.sub(r'[^A-Za-z0-9_.-]', '-', label)}"[:41]


def invoke(client, arn: str, payload: dict, sid: str, endpoint: str = ENDPOINT) -> Answer:
    """One call in the session `sid`. Returns the JSON body of the answer."""
    answer = client.invoke_agent_runtime(
        agentRuntimeArn=arn, qualifier=endpoint, runtimeSessionId=sid,
        contentType="application/json", accept="application/json", payload=json.dumps(payload).encode("utf-8"))
    body = answer["response"].read()
    try:
        decoded = json.loads(body)
    except json.JSONDecodeError as error:
        raise ToolError("the runtime answered something that is not JSON") from error
    if not isinstance(decoded, dict):
        raise ToolError("the runtime answered something that is not a JSON object")
    result = Answer(decoded)
    trace = TRACE_ID.search(f"{answer.get('traceId')} {answer.get('traceParent')}")
    if trace:
        result.trace_id = "".join(filter(None, trace.groups()))
    return result


def stop(client, arn: str, sid: str, endpoint: str = ENDPOINT) -> None:
    client.stop_runtime_session(agentRuntimeArn=arn, qualifier=endpoint, runtimeSessionId=sid)


def ledger_add(entry: dict, path: Path | None = None) -> None:
    path = path or LEDGER
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(entry, sort_keys=True) + "\n")


def ledger_open(path: Path | None = None) -> list[dict]:
    """The sessions with no `stopped` line, in order of appearance."""
    path = path or LEDGER
    if not path.exists():
        return []
    started: dict[str, dict] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        entry = json.loads(line)
        if entry.get("event") == "started":
            started[entry["session_id"]] = entry
        elif entry.get("event") == "stopped":
            started.pop(entry["session_id"], None)
    return list(started.values())


def stop_and_record(client, arn: str, sid: str, endpoint: str = ENDPOINT, path: Path | None = None) -> bool:
    """Stop a session and write the `stopped` line. A session the service no longer knows (it ended by
    its idle timeout) counts as stopped. Returns False for any other error and leaves the session open. It
    must not raise: triage.one_call stops in `finally`, and an error there would take the paid answer with it."""
    try:
        stop(client, arn, sid, endpoint)
    except Exception as error:  # noqa: BLE001 - botocore error classes differ; the code decides
        if aws_error(error) not in ("ResourceNotFoundException", "ValidationException"):
            return False
    ledger_add({"event": "stopped", "session_id": sid, "at": utc_now()}, path)
    return True


def session_with_profile(profile: str):
    """A session whose AgentCore client waits for a whole run and sends its request once. By default botocore
    gives up on an answer after 60 s and makes up to three attempts, and each one is another model run."""
    import boto3
    from botocore.config import Config

    class Session(boto3.Session):
        def client(self, name, **kwargs):
            if name == "bedrock-agentcore":
                kwargs["config"] = Config(read_timeout=READ_TIMEOUT_S, retries={"total_max_attempts": 1, "mode": "standard"})
            return super().client(name, **kwargs)

    return Session(profile_name=profile, region_name=REGION)

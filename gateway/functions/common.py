"""What the tool functions share (decisions S2, S4, T4, T5).

  serve()        the entry point of a function: tool name, input checks, the tool itself, then
                 rl_common.evidence.prepare() (redact, cut, hash) before anything is returned, and
                 one JSON log line per call. An expected failure becomes {"error", "retryable"}.
  get_runbook()  the runbook lookup of both gateways, in runbook_map.json, which
                 tools/package_lambda.py builds into the zip (decision X2). There is no search.
  account(), aws_error_code()   the function's own account, and the code of an AWS error.

serve() takes two optional steps from a function: `gate`, which runs before anything else and may
end the call (the live kill switch, decision K1), and `keep`, which receives the prepared evidence
before it is returned and may end the call too (the live tool stores every text, decision L1).

The log line holds the target, the tool, the outcome, the checked arguments (only once all of them
passed), and for a success the evidence ID, `truncated` and the redaction counts. It never holds the
text: the gateway log already stores every response body.

Standard library only at module level (decision T5).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from pathlib import Path

from gateway.functions import tool_input
from rl_common.errors import ToolError
from rl_common.evidence import Evidence, prepare

RUNBOOK_MAP_PATH = Path(__file__).resolve().parents[1] / "runbook_map.json"
ACCOUNT = re.compile(r"[0-9]{12}")

# A tool: (checked arguments, Lambda context, log line) -> the raw text, or ToolError.
Tool = Callable[[dict[str, str], object, dict], str]

_TOOLS: dict[str, dict] | None = None
_RUNBOOKS: dict[str, dict[str, str]] | None = None


def serve(
    event: object,
    context: object,
    *,
    target: str,
    tools: Mapping[str, Tool],
    source_ok: Callable[[str], bool],
    gate: Callable[[dict], None] | None = None,
    keep: Callable[[Evidence, object, dict], None] | None = None,
) -> dict:
    """One call of a tool function: the success body or the error body, and one log line."""
    log: dict = {"target": target}
    try:
        if gate is not None:
            gate(log)
        schemas = tool_schemas(tools)
        name = tool_input.tool_name(context, target, tools)
        log["tool"] = name
        arguments = tool_input.check_arguments(event, schemas[name], source_ok)
        log.update(arguments)
        evidence = prepare(tools[name](arguments, context, log))
        if keep is not None:
            keep(evidence, context, log)
    except ToolError as err:
        log["outcome"] = err.code
        print(json.dumps(log, sort_keys=True))
        return err.body()
    log.update(outcome="ok", evidence_id=evidence.evidence_id, truncated=evidence.truncated, redactions=evidence.redactions)
    print(json.dumps(log, sort_keys=True))
    return evidence.result()


def tool_schemas(tools: Mapping[str, Tool]) -> dict[str, dict]:
    """The input schema of each tool, from gateway/tools.schema.json. A function serves every tool
    of the schema and no other; anything else is a bug in the deployment."""
    global _TOOLS
    if _TOOLS is None:
        _TOOLS = tool_input.load_tools()
    if set(_TOOLS) != set(tools):
        raise ValueError(f"the tool schema lists {sorted(_TOOLS)}, this function serves {sorted(tools)}")
    return _TOOLS


def get_runbook(arguments: dict[str, str], context: object, log: dict) -> str:
    """The runbook of an exact alert name, or ToolError("not_found")."""
    alert = arguments["alert"]
    entry = runbooks().get(alert)
    if entry is None:
        raise ToolError("not_found")
    return f"Runbook for alert {alert}\nURL: {entry['url']}\n\n{entry['text']}"


def runbooks() -> dict[str, dict[str, str]]:
    global _RUNBOOKS
    if _RUNBOOKS is None:
        loaded = json.loads(RUNBOOK_MAP_PATH.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict) or not all(
            isinstance(entry, dict) and set(entry) == {"url", "text"} and all(isinstance(v, str) and v for v in entry.values())
            for entry in loaded.values()
        ):
            raise ValueError(f"{RUNBOOK_MAP_PATH.name} is not a map of alert -> {{url, text}}")
        _RUNBOOKS = loaded
    return _RUNBOOKS


def account(context: object) -> str:
    """The function's own account, from its ARN. The buckets are named with it and S3 calls name it
    as the expected owner."""
    parts = str(getattr(context, "invoked_function_arn", "")).split(":")
    if len(parts) < 5 or not ACCOUNT.fullmatch(parts[4]):
        raise ValueError("the function ARN names no account")
    return parts[4]


def aws_error_code(exc: Exception) -> str | None:
    """The error code of an AWS client error, the class name of a connection or timeout error from
    botocore or urllib3, and None for anything else (a bug, which the caller re-raises)."""
    response = getattr(exc, "response", None)
    if isinstance(response, dict) and isinstance(response.get("Error"), dict):
        return str(response["Error"].get("Code") or "unknown")
    if type(exc).__module__.split(".")[0] in {"botocore", "urllib3"}:
        return type(exc).__name__
    return None

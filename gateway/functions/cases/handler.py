"""Tool function of the cases gateway (Phase A4, brief step 6): recorded evidence and runbooks.

Lambda handler: gateway.functions.cases.handler.lambda_handler (tools/package_lambda.py builds the zip
in the repository layout). Environment: EVIDENCE_BUCKET, the evidence bucket's name.

  get_evidence  source case:cNNN, profile one of the five, pod optional. Reads
                cases/<cNNN>/<profile>.txt from the evidence bucket and names the function's own
                account, taken from its ARN, as the expected bucket owner. The role reads cases/* of
                that bucket and nothing else (bootstrap/policies/rl-tool-cases.json.tftpl). A recorded
                case has one text per profile, so a valid pod is accepted and changes nothing.
  get_runbook   source as above, alert an exact alert name. Looks the alert up in runbook_map.json,
                which tools/package_lambda.py builds into the zip (decision X2). There is no search.

Every success is rl_common.evidence.prepare() of the raw text: redacted, cut and hashed here, before
the return (decisions S2, S4), because the gateway log stores every response body. The body is
{"text", "evidence_id", "truncated"}: the same text and ID that agent.corpus gives for the same case
file. An expected failure returns {"error", "retryable"} (rl_common.errors):
  bad_input, bad_source, bad_profile, bad_pod, bad_alert, unknown_tool   from gateway.functions.tool_input
  not_found     no such case key or alert. The role has no s3:ListBucket, so S3 answers a missing key
                with AccessDenied rather than NoSuchKey; both are not_found here.
  unavailable   any other S3 error, a connection error or a timeout
The function raises only on a bug: a missing EVIDENCE_BUCKET, a function ARN without an account, a
damaged runbook map, or an evidence object that the upload could not have written (over 1 MiB, or
not UTF-8).

Each call prints one JSON log line: tool, outcome, and for a success the evidence ID, `truncated`
and the redaction counts. It never holds the text, and it names the arguments only once all of them
passed their checks.

Standard library only at module level (decision T5); boto3 comes with the Lambda runtime and is
imported on the first S3 read.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from gateway.functions import tool_input
from rl_common.errors import ToolError
from rl_common.evidence import Evidence, prepare

TARGET = "cases"
SOURCE = re.compile(r"case:(c[0-9]{3})")
RUNBOOK_MAP_PATH = Path(__file__).resolve().parents[2] / "runbook_map.json"
MAX_OBJECT_BYTES = 1 << 20
ACCOUNT = re.compile(r"[0-9]{12}")
NOT_FOUND = {"NoSuchKey", "AccessDenied", "404", "403"}

_TOOLS: dict[str, dict] | None = None
_RUNBOOKS: dict[str, dict[str, str]] | None = None
_S3 = None


def lambda_handler(event: object, context: object) -> dict:
    log: dict = {"target": TARGET}
    try:
        evidence = _call(event, context, log)
    except ToolError as err:
        log["outcome"] = err.code
        print(json.dumps(log, sort_keys=True))
        return err.body()
    log.update(outcome="ok", evidence_id=evidence.evidence_id, truncated=evidence.truncated, redactions=evidence.redactions)
    print(json.dumps(log, sort_keys=True))
    return evidence.result()


def _call(event: object, context: object, log: dict) -> Evidence:
    tools = _tools()
    name = tool_input.tool_name(context, TARGET, HANDLERS)
    log["tool"] = name
    arguments = tool_input.check_arguments(event, tools[name], lambda value: SOURCE.fullmatch(value) is not None)
    log["source"] = arguments["source"]
    return prepare(HANDLERS[name](arguments, context, log))


def _get_evidence(arguments: dict[str, str], context: object, log: dict) -> str:
    log["profile"] = arguments["profile"]
    number = SOURCE.fullmatch(arguments["source"]).group(1)
    key = f"cases/{number}/{arguments['profile']}.txt"
    bucket = os.environ["EVIDENCE_BUCKET"]
    owner = _account(context)
    try:
        response = _s3().get_object(Bucket=bucket, Key=key, ExpectedBucketOwner=owner)
        data = response["Body"].read(MAX_OBJECT_BYTES + 1)
    except Exception as exc:  # noqa: BLE001 - sorted below; anything that is not an AWS error is re-raised
        code = _aws_error_code(exc)
        if code is None:
            raise
        log["s3_error"] = code
        raise ToolError("not_found" if code in NOT_FOUND else "unavailable") from None
    if len(data) > MAX_OBJECT_BYTES:
        raise ValueError(f"{key} is larger than {MAX_OBJECT_BYTES} bytes")
    return data.decode("utf-8")


def _get_runbook(arguments: dict[str, str], context: object, log: dict) -> str:
    alert = arguments["alert"]
    log["alert"] = alert
    entry = _runbooks().get(alert)
    if entry is None:
        raise ToolError("not_found")
    return f"Runbook for alert {alert}\nURL: {entry['url']}\n\n{entry['text']}"


HANDLERS = {"get_evidence": _get_evidence, "get_runbook": _get_runbook}


def _tools() -> dict[str, dict]:
    global _TOOLS
    if _TOOLS is None:
        tools = tool_input.load_tools()
        if set(tools) != set(HANDLERS):
            raise ValueError(f"the tool schema lists {sorted(tools)}, this function serves {sorted(HANDLERS)}")
        _TOOLS = tools
    return _TOOLS


def _runbooks() -> dict[str, dict[str, str]]:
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


def _account(context: object) -> str:
    parts = str(getattr(context, "invoked_function_arn", "")).split(":")
    if len(parts) < 5 or not ACCOUNT.fullmatch(parts[4]):
        raise ValueError("the function ARN names no account")
    return parts[4]


def _aws_error_code(exc: Exception) -> str | None:
    """The error code of an AWS client error, the class name of a connection or timeout error from
    botocore or urllib3, and None for anything else (a bug, which is re-raised)."""
    response = getattr(exc, "response", None)
    if isinstance(response, dict) and isinstance(response.get("Error"), dict):
        return str(response["Error"].get("Code") or "unknown")
    if type(exc).__module__.split(".")[0] in {"botocore", "urllib3"}:
        return type(exc).__name__
    return None


def _s3():
    global _S3
    if _S3 is None:
        import boto3
        from botocore.config import Config

        # Three attempts of at most 3 + 5 seconds stay inside the 30-second Lambda timeout (decision T5).
        config = Config(connect_timeout=3, read_timeout=5, retries={"mode": "standard", "max_attempts": 3})
        _S3 = boto3.client("s3", config=config)
    return _S3

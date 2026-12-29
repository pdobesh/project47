"""Tool function of the live gateway (Phase B2, brief steps 9 and 10): evidence from a lab node.

Lambda handler: gateway.functions.live.handler.lambda_handler (tools/package_lambda.py live).
Environment: EVIDENCE_BUCKET, the evidence bucket's name.

Kill switch (decision K1). Every call first reads the SSM parameter /rl/agent/enabled, before the
tool name or any argument is looked at. Only the value "true" lets the call go on. Any other value,
and any error while reading it, ends the call with {"error": "agent disabled", "retryable": false}.
A value that was read is kept for at most 10 seconds (KILL_SWITCH_SECONDS), so `off` takes effect
within 10 seconds; an error is never kept, so the next call reads again.

  get_evidence  source exactly "live", profile one of the five, pod optional (decision S5). Sends the
                Command document rl-evidence (decision X1) with SSM Run Command to the instances
                tagged RlLiveTarget = true, the only ones the role may reach (decision L1; the tag
                is step 13 of PLAN.md): the k3s nodes of project43 and project44. They are two
                clusters, so one call reads one node only.
                SSM is asynchronous, so the function then polls ListCommandInvocations:
                  more than one instance listed                             no_target
                  no invocation 5 seconds after the send (TARGET_SECONDS)   no_target
                  the invocation not finished 20 seconds after the send     timeout
                Nothing is read or stored in these cases. With more than one instance, the log line
                holds their number in `instances`.
                The finished invocation is read with GetCommandInvocation. The text is a header
                line with the instance and the status, the standard output, and the standard error
                if there is any. A failed command is evidence too: its status is in the header.
  get_runbook   source exactly "live", alert an exact alert name: gateway.functions.common.get_runbook,
                the same lookup as on the cases gateway.

Test hook (Brief 9, the loop drill). It exists only to make get_evidence fail on purpose. After the
kill switch and the argument checks, every get_evidence call reads the SSM parameter
/rl/drill/tool-fault, never from a cache. Only `retryable-until:<10 digits>` with a time that is still
in the future ends the call, before any command is sent, with
{"error": "unavailable", "retryable": true}; the log line then holds fault_hook "active". The model
cannot tell it from a failed dependency. Everything else means off: `off`, an expired or malformed
value, a missing parameter, any error while reading (logged as fault_hook_error). get_runbook never
reads it.

Every success is redacted, cut and hashed (rl_common.evidence.prepare) and then stored as
live/<evidence_id>.txt in the evidence bucket before it is returned (decision L1), so a later reader
can look up any evidence ID the agent cites (decision S2). If the store fails, nothing is returned.

Expected failures, as {"error", "retryable"} (rl_common.errors): agent disabled; bad_input,
bad_source, bad_profile, bad_pod, bad_alert, unknown_tool (gateway.functions.tool_input); not_found
(an unknown alert); no_target; timeout; unavailable (an SSM or S3 error, a connection error). The
function raises only on a bug: a missing EVIDENCE_BUCKET, a function ARN without an account, a
damaged runbook map, or an SSM answer of an unexpected shape.

Standard library only at module level (decision T5); boto3 comes with the Lambda runtime and is
imported on the first AWS call.
"""

from __future__ import annotations

import os
import re
import time

from gateway.functions import common
from rl_common.errors import ToolError
from rl_common.evidence import Evidence

TARGET = "live"
KILL_SWITCH = "/rl/agent/enabled"
KILL_SWITCH_SECONDS = 10.0
FAULT_HOOK = "/rl/drill/tool-fault"  # created by project49, infra/drills
FAULT_VALUE = re.compile(r"retryable-until:([0-9]{10})")  # fullmatch only
DOCUMENT = "rl-evidence"
LIVE_TAG = ("RlLiveTarget", "true")  # the tag in rl-tool-live's SendCommand condition
TARGET_SECONDS = 5.0
POLL_SECONDS = 20.0
POLL_INTERVAL = 1.0
FINISHED = {"Success", "Failed", "Cancelled", "TimedOut"}
NOT_YET = {"InvalidCommandId"}  # the command is not listed yet right after the send

# Clock and sleep, replaced by the tests.
_clock = time.monotonic
_sleep = time.sleep
_time = time.time  # unix seconds, for the expiry of the test hook

_SSM = None
_S3 = None
_SWITCH: tuple[float, bool] | None = None  # (when it was read, enabled)


def lambda_handler(event: object, context: object) -> dict:
    return common.serve(
        event, context, target=TARGET, tools=HANDLERS, source_ok=lambda value: value == "live", gate=_gate, keep=_keep
    )


# --- kill switch (K1) -------------------------------------------------------------------------------


def _gate(log: dict) -> None:
    if not _enabled(log):
        raise ToolError("agent disabled")


def _enabled(log: dict) -> bool:
    global _SWITCH
    now = _clock()
    if _SWITCH is not None and now - _SWITCH[0] < KILL_SWITCH_SECONDS:
        log["enabled"] = _SWITCH[1]
        return _SWITCH[1]
    try:
        value = _ssm().get_parameter(Name=KILL_SWITCH)["Parameter"]["Value"]
    except Exception as exc:  # noqa: BLE001 - any read error means disabled, a bug included (K1)
        log["kill_switch_error"] = common.aws_error_code(exc) or type(exc).__name__
        return False
    _SWITCH = (now, value == "true")
    log["enabled"] = _SWITCH[1]
    return _SWITCH[1]


# --- test hook (Brief 9) ----------------------------------------------------------------------------


def _fault_injected(log: dict) -> bool:
    """True only while the hook holds a time in the future. Off is the answer to every doubt."""
    try:
        value = _ssm().get_parameter(Name=FAULT_HOOK)["Parameter"]["Value"]
        match = FAULT_VALUE.fullmatch(value)
        return match is not None and _time() < int(match.group(1))
    except Exception as exc:  # noqa: BLE001 - any error means off, a bug included: the hook never breaks the tool
        log["fault_hook_error"] = common.aws_error_code(exc) or type(exc).__name__
        return False


# --- get_evidence (L1) ------------------------------------------------------------------------------


def _get_evidence(arguments: dict[str, str], context: object, log: dict) -> str:
    if _fault_injected(log):
        log["fault_hook"] = "active"
        raise ToolError("unavailable")
    parameters = {"profile": [arguments["profile"]]}
    if "pod" in arguments:
        parameters["pod"] = [arguments["pod"]]
    ssm = _ssm()
    start = _clock()
    command = _aws(log, "ssm_error", lambda: ssm.send_command(
        DocumentName=DOCUMENT,
        Targets=[{"Key": f"tag:{LIVE_TAG[0]}", "Values": [LIVE_TAG[1]]}],
        Parameters=parameters,
        Comment=f"rl-tool-live {arguments['profile']}",
    ))
    command_id = command["Command"]["CommandId"]
    log["command_id"] = command_id
    while True:
        statuses = _invocations(ssm, command_id, log)
        if len(statuses) > 1:  # two clusters run: their logs never go into one answer
            log["instances"] = len(statuses)
            raise ToolError("no_target")
        elapsed = _clock() - start
        if statuses and FINISHED.issuperset(statuses.values()):
            break
        if not statuses and elapsed >= TARGET_SECONDS:
            raise ToolError("no_target")
        if elapsed >= POLL_SECONDS:
            raise ToolError("timeout")
        _sleep(POLL_INTERVAL)
    log["instances"] = len(statuses)
    instance = next(iter(statuses))
    result = _aws(log, "ssm_error", lambda: ssm.get_command_invocation(CommandId=command_id, InstanceId=instance))
    return _section(instance, result)


def _invocations(ssm, command_id: str, log: dict) -> dict[str, str]:
    """Instance ID -> invocation status, every page. Empty while SSM has not resolved the targets."""
    statuses: dict[str, str] = {}
    token = None
    while True:
        kwargs = {"CommandId": command_id} | ({"NextToken": token} if token else {})
        try:
            page = ssm.list_command_invocations(**kwargs)
        except Exception as exc:  # noqa: BLE001 - sorted below
            code = common.aws_error_code(exc)
            if code in NOT_YET:
                return {}
            if code is None:
                raise
            log["ssm_error"] = code
            raise ToolError("unavailable") from None
        for invocation in page["CommandInvocations"]:
            statuses[invocation["InstanceId"]] = invocation["Status"]
        token = page.get("NextToken")
        if not token:
            return statuses


def _section(instance: str, result: dict) -> str:
    lines = [f"instance {instance} status {result['Status']}"]
    output = result.get("StandardOutputContent") or ""
    error = result.get("StandardErrorContent") or ""
    lines.append(output.rstrip("\n") if output else "(no output)")
    if error:
        lines += ["--- stderr ---", error.rstrip("\n")]
    return "\n".join(lines)


HANDLERS = {"get_evidence": _get_evidence, "get_runbook": common.get_runbook}


# --- store every returned text (L1, S2) -------------------------------------------------------------


def _keep(evidence: Evidence, context: object, log: dict) -> None:
    key = f"live/{evidence.evidence_id}.txt"
    bucket = os.environ["EVIDENCE_BUCKET"]
    owner = common.account(context)
    _aws(log, "s3_error", lambda: _s3().put_object(
        Bucket=bucket,
        Key=key,
        Body=evidence.text.encode("utf-8"),
        ContentType="text/plain; charset=utf-8",
        ExpectedBucketOwner=owner,
    ))


# --- AWS --------------------------------------------------------------------------------------------


def _aws(log: dict, field: str, call):
    """One AWS call: its answer, or ToolError("unavailable") for an AWS or connection error."""
    try:
        return call()
    except Exception as exc:  # noqa: BLE001 - anything that is not an AWS error is re-raised
        code = common.aws_error_code(exc)
        if code is None:
            raise
        log[field] = code
        raise ToolError("unavailable") from None


def _config():
    from botocore.config import Config

    # Short timeouts and two attempts: the kill switch, the send, 20 seconds of polling, the reads
    # and the store must fit into the 30-second Lambda timeout (decision T5).
    return Config(connect_timeout=2, read_timeout=3, retries={"mode": "standard", "max_attempts": 2})


def _ssm():
    global _SSM
    if _SSM is None:
        import boto3

        _SSM = boto3.client("ssm", config=_config())
    return _SSM


def _s3():
    global _S3
    if _S3 is None:
        import boto3

        _S3 = boto3.client("s3", config=_config())
    return _S3

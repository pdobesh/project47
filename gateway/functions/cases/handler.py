"""Tool function of the cases gateway (Phase A4, brief step 6): recorded evidence and runbooks.

Lambda handler: gateway.functions.cases.handler.lambda_handler (tools/package_lambda.py builds the zip
in the repository layout). Environment: EVIDENCE_BUCKET, the evidence bucket's name.

  get_evidence  source case:cNNN, profile one of the five, pod optional. Reads
                cases/<cNNN>/<profile>.txt from the evidence bucket and names the function's own
                account, taken from its ARN, as the expected bucket owner. The role reads cases/* of
                that bucket and nothing else (bootstrap/policies/rl-tool-cases.json.tftpl). A recorded
                case has one text per profile, so a valid pod is accepted and changes nothing.
  get_runbook   source as above, alert an exact alert name: gateway.functions.common.get_runbook.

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

Each call prints one JSON log line (gateway.functions.common.serve): it never holds the text.

Standard library only at module level (decision T5); boto3 comes with the Lambda runtime and is
imported on the first S3 read.
"""

from __future__ import annotations

import os
import re

from gateway.functions import common
from rl_common.errors import ToolError

TARGET = "cases"
SOURCE = re.compile(r"case:(c[0-9]{3})")
MAX_OBJECT_BYTES = 1 << 20
NOT_FOUND = {"NoSuchKey", "AccessDenied", "404", "403"}

_S3 = None


def lambda_handler(event: object, context: object) -> dict:
    return common.serve(event, context, target=TARGET, tools=HANDLERS, source_ok=lambda value: SOURCE.fullmatch(value) is not None)


def _get_evidence(arguments: dict[str, str], context: object, log: dict) -> str:
    number = SOURCE.fullmatch(arguments["source"]).group(1)
    key = f"cases/{number}/{arguments['profile']}.txt"
    bucket = os.environ["EVIDENCE_BUCKET"]
    owner = common.account(context)
    try:
        response = _s3().get_object(Bucket=bucket, Key=key, ExpectedBucketOwner=owner)
        data = response["Body"].read(MAX_OBJECT_BYTES + 1)
    except Exception as exc:  # noqa: BLE001 - sorted below; anything that is not an AWS error is re-raised
        code = common.aws_error_code(exc)
        if code is None:
            raise
        log["s3_error"] = code
        raise ToolError("not_found" if code in NOT_FOUND else "unavailable") from None
    if len(data) > MAX_OBJECT_BYTES:
        raise ValueError(f"{key} is larger than {MAX_OBJECT_BYTES} bytes")
    return data.decode("utf-8")


HANDLERS = {"get_evidence": _get_evidence, "get_runbook": common.get_runbook}


def _s3():
    global _S3
    if _S3 is None:
        import boto3
        from botocore.config import Config

        # Three attempts of at most 3 + 5 seconds stay inside the 30-second Lambda timeout (decision T5).
        config = Config(connect_timeout=3, read_timeout=5, retries={"mode": "standard", "max_attempts": 3})
        _S3 = boto3.client("s3", config=config)
    return _S3

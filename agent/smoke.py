"""First task of Brief 5: one Converse call to the triage model with profile rl-triage.

Prints who called, the reply, the stop reason, token usage, latency and cost. On failure it prints
the exact error (stage, exception class, AWS error code, message, HTTP status, request ID) and exits 1.
No retries, so the first error is the one reported.
"""
from __future__ import annotations

import argparse
import sys
import time

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from agent import pricing

PROMPT = "Reply with the single word OK."


def report_failure(stage: str, exc: Exception) -> int:
    print(f"FAILED at {stage}", file=sys.stderr)
    print(f"  exception   {type(exc).__module__}.{type(exc).__name__}", file=sys.stderr)
    if isinstance(exc, ClientError):
        err = exc.response.get("Error", {})
        meta = exc.response.get("ResponseMetadata", {})
        print(f"  code        {err.get('Code')}", file=sys.stderr)
        print(f"  message     {err.get('Message')}", file=sys.stderr)
        print(f"  http        {meta.get('HTTPStatusCode')}", file=sys.stderr)
        print(f"  request_id  {meta.get('RequestId')}", file=sys.stderr)
    else:
        print(f"  message     {exc}", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--profile", default="rl-triage", help="AWS CLI profile (default: %(default)s)")
    parser.add_argument("--region", default="eu-north-1", help="(default: %(default)s)")
    parser.add_argument("--model", default="amazon.nova-lite-v1:0", help="(default: %(default)s)")
    args = parser.parse_args(argv)

    config = Config(retries={"total_max_attempts": 1, "mode": "standard"}, connect_timeout=10, read_timeout=60)
    stage = "session"
    try:
        session = boto3.Session(profile_name=args.profile, region_name=args.region)
        stage = "sts:GetCallerIdentity"
        caller = session.client("sts", config=config).get_caller_identity()["Arn"]
        stage = "bedrock-runtime:Converse"
        runtime = session.client("bedrock-runtime", config=config)
        started = time.perf_counter()
        response = runtime.converse(
            modelId=args.model,
            messages=[{"role": "user", "content": [{"text": PROMPT}]}],
            inferenceConfig={"maxTokens": 5, "temperature": 0},
        )
        wall_ms = round((time.perf_counter() - started) * 1000)
    except (ClientError, BotoCoreError) as exc:
        return report_failure(stage, exc)

    text = "".join(block.get("text", "") for block in response["output"]["message"]["content"]).strip()
    usage = response["usage"]
    print(f"caller      {caller}")
    print(f"model       {args.model} in {args.region}")
    print(f"reply       {text!r}")
    print(f"stopReason  {response['stopReason']}")
    print(f"tokens      input {usage['inputTokens']}, output {usage['outputTokens']}, total {usage['totalTokens']}")
    print(f"latency     {response['metrics']['latencyMs']} ms (model), {wall_ms} ms (wall)")
    try:
        prices = pricing.load()
        if prices["model_id"] == args.model and prices["region"] == args.region:
            cost = pricing.cost_usd(prices, usage["inputTokens"], usage["outputTokens"])
            print(f"cost        {cost:.10f} USD (prices published {prices['source']['publication_date']})")
    except FileNotFoundError:
        print("cost        unknown: run pricing.py first")
    return 0 if text.upper().startswith("OK") else 1


if __name__ == "__main__":
    sys.exit(main())

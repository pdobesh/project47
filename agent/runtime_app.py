"""Entry point of the agent on AgentCore Runtime (decisions A3, A8 and A10).

The Runtime starts it from the root of the zip as ["opentelemetry-instrument", "runtime_app.py"];
tools/package_agent.py puts this file there, next to the packages agent/ and rl_common/.

Requests (decision A8):
- {"mode": "info"}: the release data from the environment, without a model call, so the rollback
  test can tell versions apart without tokens.
- {"mode": "triage", "alert": "<name>"}: one triage run through the live gateway as the role of the
  Runtime (decision A3). The code sets `source = "live"` in every tool call. The response carries the
  record of the run (decision A7): outcome with the raw and the checked proposal, counters, the
  evidence IDs and the tool calls as sent. Evidence texts are not in it: the live tool stored them.
- {"mode": "selfcheck"}: rows 17 to 22 of the Brief 6 decision matrix, called as the role of the Runtime
  (agent.selfcheck). No model call. It needs both gateway URLs, RL_GATEWAY_URL and RL_CASES_GATEWAY_URL;
  only this mode reads the second one.
Any other request gets {"error": "bad_mode", "retryable": false}; a bad alert name gets
{"error": "bad_alert", "retryable": false}; a missing or wrong environment variable gets
{"error": "config", "retryable": false}.

Telemetry (decisions O1 to O3): as __main__ this file installs the allow-list of agent.telemetry before
the server starts. A triage run writes one JSON line for the metrics, and the spans are exported before
the answer goes back, because the caller then stops the session.

Nothing per run at import time (A10): importing this module creates the app object and nothing else,
no AWS client, no MCP connection, no run ID, no timestamp and no random value. On platform version V2
the state at the first passing health check is the snapshot every session starts from.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

import re
from dataclasses import dataclass

from bedrock_agentcore.runtime import BedrockAgentCoreApp

# Set by infra-agent/ (decision T2). Release data only: none of them is a secret.
RELEASE_VARIABLES = {
    "release": "RL_RELEASE",
    "prompt_hash": "RL_PROMPT_HASH",
    "model_id": "RL_MODEL_ID",
    "region": "RL_REGION",
}
BAD_MODE = {"error": "bad_mode", "retryable": False}
BAD_ALERT = {"error": "bad_alert", "retryable": False}
CONFIG = {"error": "config", "retryable": False}
GATEWAY_URL = "RL_GATEWAY_URL"
LIVE_SOURCE = "live"

app = BedrockAgentCoreApp()


def info(env: Mapping[str, str]) -> dict:
    """The release this session runs, as the environment names it. A missing variable is null."""
    return {"mode": "info", **{key: env.get(name) or None for key, name in RELEASE_VARIABLES.items()}}


@dataclass(frozen=True)
class LiveTarget:
    """What agent.tools.ToolRunner needs of a run: the `source` the code writes and the alert."""

    alert: str
    source: str = LIVE_SOURCE


def triage(alert: object, env: Mapping[str, str]) -> dict:
    """One triage run. Every failure of the run itself ends as an escalate answer in the record; the
    request errors (alert, configuration) are the caller's and are returned as error bodies."""
    from agent import answer, core, model, prompts, strands_tools, telemetry, tools
    from rl_common import schema

    if not isinstance(alert, str) or not re.match(schema.ALERT_PATTERN, alert):
        return dict(BAD_ALERT)
    try:
        gateway = tools.GatewayTools(env.get(GATEWAY_URL), None, kind="live")  # checks the URL, connects nothing
        llm = model.build(env)  # creates the Bedrock client, so it comes after every check that can fail
    except ValueError:  # model.ConfigError and the endpoint check: the message may name a variable, not a value
        return dict(CONFIG)
    system_prompt = prompts.system_prompt()
    runner = tools.ToolRunner(LiveTarget(alert), gateway)
    try:
        with gateway:
            result = core.run_triage(
                alert,
                lambda guard: strands_tools.build(runner, lambda agent, detail: guard.stop(agent, "gateway_error", detail)),
                llm,
                system_prompt,
            )
        record = result.as_dict()
    except Exception as error:  # noqa: BLE001 - the connection to the gateway failed: no run, still an escalate
        record = {"outcome": answer.escalate("gateway_error", type(error).__name__).as_dict()}
    telemetry.log_run(record, runner.calls, env.get(RELEASE_VARIABLES["release"]))
    return {**info(env), "mode": "triage", "alert": alert, "triage": record, "tool_calls": runner.calls}


def selfcheck(env: Mapping[str, str]) -> dict:
    """The matrix rows of rl-agent (decision A8). A missing or wrong gateway URL is the caller's: config."""
    from agent import selfcheck as matrix_rows

    try:
        document = matrix_rows.run(env)
    except ValueError:  # the endpoint check: the message may name a variable, not a value
        return dict(CONFIG)
    return {**info(env), "mode": "selfcheck", **document}


@app.entrypoint
def invoke(payload: dict) -> dict:
    mode = payload.get("mode") if isinstance(payload, dict) else None
    if mode == "info":
        return info(os.environ)
    if mode not in ("triage", "selfcheck"):
        return dict(BAD_MODE)
    from agent import telemetry

    try:
        return triage(payload.get("alert"), os.environ) if mode == "triage" else selfcheck(os.environ)
    finally:
        telemetry.flush()


if __name__ == "__main__":
    from agent import telemetry

    telemetry.install()
    app.run()

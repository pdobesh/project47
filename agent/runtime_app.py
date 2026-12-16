"""Entry point of the agent on AgentCore Runtime (decisions A3, A8 and A10).

The Runtime starts it from the root of the zip as ["opentelemetry-instrument", "runtime_app.py"];
tools/package_agent.py puts this file there, next to the packages agent/ and rl_common/.

Phase A8 (packaging) needs the entry file and its imports, so this version answers only
{"mode": "info"}: the release data from the environment, without a model call, so the rollback test
can tell versions apart without tokens. Phase A6 adds "triage" and "selfcheck". Any other request
gets {"error": "bad_mode", "retryable": false}.

Nothing per run at import time (A10): importing this module creates the app object and nothing else,
no AWS client, no MCP connection, no run ID, no timestamp and no random value. On platform version V2
the state at the first passing health check is the snapshot every session starts from.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

from bedrock_agentcore.runtime import BedrockAgentCoreApp

# Set by infra-agent/ (decision T2). Release data only: none of them is a secret.
RELEASE_VARIABLES = {
    "release": "RL_RELEASE",
    "prompt_hash": "RL_PROMPT_HASH",
    "model_id": "RL_MODEL_ID",
    "region": "RL_REGION",
}
BAD_MODE = {"error": "bad_mode", "retryable": False}

app = BedrockAgentCoreApp()


def info(env: Mapping[str, str]) -> dict:
    """The release this session runs, as the environment names it. A missing variable is null."""
    return {"mode": "info", **{key: env.get(name) or None for key, name in RELEASE_VARIABLES.items()}}


@app.entrypoint
def invoke(payload: dict) -> dict:
    mode = payload.get("mode") if isinstance(payload, dict) else None
    if mode == "info":
        return info(os.environ)
    return dict(BAD_MODE)


if __name__ == "__main__":
    app.run()

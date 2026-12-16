"""The model of the triage agent (PLAN.md, decision A2): Strands' BedrockModel, every argument set.

    model = build(os.environ)

The model ID and the Region come from RL_MODEL_ID and RL_REGION. A missing or empty variable is an
error, never a fallback: Strands 1.69.0 would otherwise pick a Claude model and the Region us-west-2.
The Region must be eu-north-1, the lab's only Region. The AWS identity comes from the environment
(AWS_PROFILE on the laptop, the role rl-agent on the Runtime), never from a boto3 session here,
because BedrockModel refuses region_name together with boto_session.

Two differences from the plan's first draft, both from Brief 6's first live run (2026-12-15) with
Nova Lite: max_tokens is 2000, not 800, and top-k is 1. With 800 tokens and no top-k, Nova Lite
ended tool calls with ModelErrorException; the Nova tool-use guide asks for greedy decoding and room
for its <thinking> block before a tool call.

The Bedrock client's read timeout (60 s) is below the run's wall-clock limit (agent.limits, 90 s):
with streaming off, a hanging call cannot be cancelled before the client gives up on it.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

ENV_MODEL_ID = "RL_MODEL_ID"
ENV_REGION = "RL_REGION"
REGION = "eu-north-1"
TEMPERATURE = 0.0
MAX_TOKENS = 2000
TOP_K = 1
STREAMING = False
READ_TIMEOUT_S = 60
CONNECT_TIMEOUT_S = 10
# botocore's own retries, first call included. Strands retries throttling on top of this.
MAX_ATTEMPTS = 2
# One foundation model ID (provider.model[:version]), as rl-agent's policy allows it: no geo prefix
# such as eu., no ARN, no wildcard.
MODEL_ID_PATTERN = re.compile(r"[a-z0-9-]+\.[A-Za-z0-9.:-]+")


class ConfigError(ValueError):
    """The environment does not name a usable model or Region."""


@dataclass(frozen=True)
class Settings:
    model_id: str
    region: str


def settings(env: Mapping[str, str]) -> Settings:
    """Read and check RL_MODEL_ID and RL_REGION. Raises ConfigError, never falls back."""
    missing = [name for name in (ENV_MODEL_ID, ENV_REGION) if not env.get(name, "").strip()]
    if missing:
        raise ConfigError(f"missing environment variable(s): {', '.join(missing)}")
    model_id, region = env[ENV_MODEL_ID].strip(), env[ENV_REGION].strip()
    if region != REGION:
        raise ConfigError(f"{ENV_REGION} must be {REGION}, not {region!r}")
    if model_id.count(".") != 1 or not MODEL_ID_PATTERN.fullmatch(model_id):
        raise ConfigError(f"{ENV_MODEL_ID} must be one foundation model ID such as amazon.nova-lite-v1:0")
    return Settings(model_id, region)


def arguments(config: Settings) -> dict:
    """Every argument given to BedrockModel, as plain values (the unit test reads these)."""
    return {
        "model_id": config.model_id,
        "region_name": config.region,
        "temperature": TEMPERATURE,
        "max_tokens": MAX_TOKENS,
        "streaming": STREAMING,
        "additional_request_fields": {"inferenceConfig": {"topK": TOP_K}},
    }


def client_config():
    """The botocore Config of the Bedrock runtime client."""
    from botocore.config import Config

    return Config(
        read_timeout=READ_TIMEOUT_S,
        connect_timeout=CONNECT_TIMEOUT_S,
        retries={"total_max_attempts": MAX_ATTEMPTS, "mode": "standard"},
    )


def build(env: Mapping[str, str]):
    """The BedrockModel for this run. Creates the boto3 client, so call it per request, not at import."""
    from strands.models import BedrockModel  # not at module level: no AWS client at import (A10)

    return BedrockModel(boto_client_config=client_config(), **arguments(settings(env)))

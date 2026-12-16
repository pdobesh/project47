"""agent.model (PLAN.md, decision A2): every BedrockModel argument is set, nothing falls back."""

from __future__ import annotations

import pytest

from agent import limits, model

ENV = {"RL_MODEL_ID": "amazon.nova-lite-v1:0", "RL_REGION": "eu-north-1"}


def test_arguments_are_all_set():
    args = model.arguments(model.settings(ENV))
    assert args == {
        "model_id": "amazon.nova-lite-v1:0",
        "region_name": "eu-north-1",
        "temperature": 0.0,
        "max_tokens": 2000,
        "streaming": False,
        "additional_request_fields": {"inferenceConfig": {"topK": 1}},
    }


@pytest.mark.parametrize("missing", ["RL_MODEL_ID", "RL_REGION"])
@pytest.mark.parametrize("value", [None, "", "  "])
def test_missing_variable_is_an_error(missing, value):
    env = dict(ENV)
    if value is None:
        del env[missing]
    else:
        env[missing] = value
    with pytest.raises(model.ConfigError, match=missing):
        model.settings(env)


@pytest.mark.parametrize("region", ["us-west-2", "eu-central-1", "EU-NORTH-1"])
def test_region_must_be_eu_north_1(region):
    with pytest.raises(model.ConfigError, match="eu-north-1"):
        model.settings({**ENV, "RL_REGION": region})


@pytest.mark.parametrize(
    "model_id",
    [
        "eu.amazon.nova-lite-v1:0",  # geo inference profile
        "global.anthropic.claude-sonnet-4-6",  # Strands' default
        "amazon.*",
        "arn:aws:bedrock:eu-north-1::foundation-model/amazon.nova-lite-v1:0",
        "nova-lite",
    ],
)
def test_model_id_must_be_one_foundation_model(model_id):
    with pytest.raises(model.ConfigError):
        model.settings({**ENV, "RL_MODEL_ID": model_id})


def test_read_timeout_is_below_the_wall_clock():
    pytest.importorskip("botocore", reason="boto3 is not in requirements-ci.txt")
    config = model.client_config()
    assert config.read_timeout == model.READ_TIMEOUT_S
    assert config.read_timeout + config.connect_timeout < limits.Limits().wall_clock_s
    assert config.retries == {"total_max_attempts": 2, "mode": "standard"}


def test_build_passes_every_argument_to_bedrock_model(monkeypatch):
    pytest.importorskip("strands", reason="the agent packages are not in requirements-ci.txt")
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    built = model.build(ENV)
    config = built.get_config()
    assert config["model_id"] == "amazon.nova-lite-v1:0"
    assert config["temperature"] == 0.0
    assert config["max_tokens"] == 2000
    assert config["streaming"] is False
    assert config["additional_request_fields"] == {"inferenceConfig": {"topK": 1}}
    assert built.client.meta.region_name == "eu-north-1"
    assert built.client.meta.config.read_timeout == model.READ_TIMEOUT_S


def test_import_creates_no_client():
    """In a fresh interpreter: importing agent.model loads neither boto3, botocore nor Strands."""
    import subprocess
    import sys
    from pathlib import Path

    code = "import sys, agent.model; print(sorted(m for m in ('boto3', 'botocore', 'strands') if m in sys.modules))"
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[2], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == "[]"

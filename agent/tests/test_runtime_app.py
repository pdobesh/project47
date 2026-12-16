"""agent.runtime_app as far as Phase A8 needs it: the info mode, and nothing per run at import (A10)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("bedrock_agentcore", reason="the agent packages are not in requirements-ci.txt")

from agent import runtime_app  # noqa: E402

REPO = Path(__file__).resolve().parents[2]


def test_info_returns_the_release_data_from_the_environment(monkeypatch):
    monkeypatch.setenv("RL_RELEASE", "1.0.0+abc1234")
    monkeypatch.setenv("RL_PROMPT_HASH", "f" * 64)
    monkeypatch.setenv("RL_MODEL_ID", "amazon.nova-lite-v1:0")
    monkeypatch.delenv("RL_REGION", raising=False)
    assert runtime_app.invoke({"mode": "info"}) == {
        "mode": "info",
        "release": "1.0.0+abc1234",
        "prompt_hash": "f" * 64,
        "model_id": "amazon.nova-lite-v1:0",
        "region": None,
    }


@pytest.mark.parametrize("payload", [{"mode": "triage"}, {"mode": "selfcheck"}, {}, {"mode": None}, "info", None])
def test_every_other_request_is_bad_mode(payload):
    assert runtime_app.invoke(payload) == {"error": "bad_mode", "retryable": False}


def test_import_creates_no_aws_client_and_no_run_data():
    """In a fresh interpreter, with every way to an AWS client or a UUID patched to fail.

    The libraries are imported first: OpenTelemetry calls uuid4() for its own context keys when it
    is imported, which is no run data. What is checked is the import of this module, the creation
    of the app object included. The clock is not patched: BedrockAgentCoreApp() stores time.time()
    for its ping status, and that is in the V2 snapshot wherever the app is created, because the
    snapshot is taken after app.run() serves the first health check."""
    code = """
import uuid, boto3, botocore.session
import bedrock_agentcore.runtime
def refuse(*args, **kwargs):
    raise AssertionError("called at import time")
boto3.client = boto3.resource = refuse
boto3.session.Session.__init__ = refuse
botocore.session.get_session = refuse
uuid.uuid4 = uuid.uuid1 = refuse
import agent.runtime_app
print("ok")
"""
    out = subprocess.run([sys.executable, "-c", code], cwd=REPO, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.strip().endswith("ok")

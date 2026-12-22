"""The process test_telemetry.py watches: the agent as the Runtime starts it, without AWS.

    python agent/tests/telemetry_child.py filter|control

Real: the start through OpenTelemetry's auto-instrumentation with the AWS distribution (what the command
opentelemetry-instrument does), runtime_app.py as __main__, the HTTP app, Strands, and the Bedrock client
with its instrumentation. Stand-ins: the web server (the requests go to the app in memory), Bedrock's HTTP
answers, the gateway, and the exporters, which write to stdout. A connection to another machine raises.

Every text that must stay inside carries CANARY and a word for where it comes from. `control` leaves
telemetry.install() out: it shows that these four runs do write the canaries when nothing filters them.
"""

import asyncio
import io
import json
import os
import runpy
import socket
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))


def local_only(function, host):
    def guarded(*args, **kwargs):
        if host(args) not in ("127.0.0.1", "::1", "localhost"):
            raise OSError("this test may not use the network")
        return function(*args, **kwargs)

    return guarded


socket.getaddrinfo = local_only(socket.getaddrinfo, lambda args: args[0])
socket.socket.connect = local_only(socket.socket.connect, lambda args: args[1][0])

from opentelemetry.instrumentation.auto_instrumentation import initialize  # noqa: E402

initialize(swallow_exceptions=False)

import httpx2  # noqa: E402
from bedrock_agentcore.runtime import BedrockAgentCoreApp  # noqa: E402
from bedrock_agentcore.runtime.models import SESSION_HEADER  # noqa: E402
from botocore import UNSIGNED  # noqa: E402
from botocore.awsrequest import AWSResponse  # noqa: E402
from botocore.config import Config  # noqa: E402

from agent import model, prompts, telemetry, tools  # noqa: E402
from agent.tests.fake_model import ScriptedModel, call  # noqa: E402
from rl_common.evidence import prepare  # noqa: E402

EVIDENCE = "CANARY-EVIDENCE /dev/root 97% /"
REPORT = {
    "root_cause": "disk_full_deleted_open", "confidence": 0.9, "evidence_ids": [prepare(EVIDENCE).evidence_id],
    "action_class": "runbook_step", "runbook_step": "release_deleted_open_files", "revert_commit": None,
    "summary": "CANARY-ANSWER deleted files are held open",
}  # fmt: skip


class Gateway:
    endpoint = "fake"

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return None

    def call(self, tool, arguments):
        return prepare(EVIDENCE).result()


class Raw(io.BytesIO):
    def stream(self, **kwargs):
        yield self.read()


def converse(name, tool_input):
    """Bedrock's HTTP answer: some text and one tool call."""
    content = [{"text": "CANARY-THINKING"}, {"toolUse": {"toolUseId": f"tooluse_{name}", "name": name, "input": tool_input}}]
    return {
        "output": {"message": {"role": "assistant", "content": content}}, "stopReason": "tool_use",
        "usage": {"inputTokens": 1000, "outputTokens": 50, "totalTokens": 1050}, "metrics": {"latencyMs": 5},
    }  # fmt: skip


def bedrock():
    """The real BedrockModel. botocore takes the answer of a before-send handler instead of sending."""
    built = real_build(os.environ)
    answers = iter([converse("get_evidence", {"profile": "node_disk"}), converse("report_triage", REPORT)])

    def send(request, **kwargs):
        body = json.dumps(next(answers)).encode()
        return AWSResponse(request.url, 200, {"Content-Type": "application/json"}, Raw(body))

    built.client.meta.events.register("before-send.bedrock-runtime.Converse", send)
    return built


def failing(index):
    raise RuntimeError("CANARY-ERROR the service quotes the prompt")


RUNS = {
    "a complete run": bedrock,
    "a tool that does not exist": lambda: ScriptedModel([call("CANARY-TOOL", {"path": "/"})]),
    "tool input that is not JSON": lambda: ScriptedModel([call("get_evidence", 'CANARY-INPUT {"profile"')] * 2),
    "a model error": lambda: ScriptedModel(failing),
}
real_build, real_prompt = model.build, prompts.system_prompt
model.client_config = lambda: Config(signature_version=UNSIGNED)
prompts.system_prompt = lambda: real_prompt() + "\nCANARY-PROMPT"
tools.GatewayTools = Gateway


def serve(app, **kwargs):
    """In place of the web server: one request per run, handed to the app in memory."""

    async def ask():
        reasons = {}
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://agent", timeout=60) as client:
            for number, (name, build) in enumerate(RUNS.items()):
                model.build = lambda env, build=build: build()
                session = f"rl-triage-test-{number}-{'0' * 32}"
                answer = await client.post(
                    "/invocations",
                    json={"mode": "triage", "alert": "NodeFilesystemAlmostFull"},
                    headers={SESSION_HEADER: session, "baggage": f"session.id={session}"},  # as the Runtime sends them
                )
                reasons[name] = answer.json()["triage"]["outcome"]["violation"]
        return reasons

    switches = {name: os.environ.get(name) for name in telemetry.CAPTURE_OFF}
    print(json.dumps({"reasons": asyncio.run(ask()), "switches": switches}), flush=True)


BedrockAgentCoreApp.run = serve
if sys.argv[1] == "control":
    telemetry.install = lambda: None
runpy.run_path(str(REPO / "agent" / "runtime_app.py"), run_name="__main__")

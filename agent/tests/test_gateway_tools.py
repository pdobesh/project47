"""agent.tools.GatewayTools and the agent's command line without AWS: mcp_client.connect() is a fake.

GatewayTools runs the asynchronous MCP client in a blocking portal of anyio, which only the agent's
venv has (requirements-agent.txt); CI skips these tests.
"""

from __future__ import annotations

import json
import os

import pytest

from agent import local as agent
from agent import mcp_client, tools
from agent.corpus import CASES_DIR
from agent.tests.fakes import Scripted, evidence_use, report, response
from agent.tests.test_mcp_client import GATEWAY_DENIAL, URL, FakeClient, text_result, use_client
from rl_common import policy

pytest.importorskip("anyio")
pytest.importorskip("strands", reason="the agent packages are not in requirements-ci.txt")

from agent.tests import fake_model  # noqa: E402

CASE = CASES_DIR / "disk-01"  # c011
SERVED = ["cases___get_evidence", "cases___get_runbook"]


class GatewayClient(FakeClient):
    """Answers like the cases gateway: the body of the local tools as one JSON text block."""

    def __init__(self, tools_served=SERVED, error: BaseException | None = None, result: object = None):
        super().__init__(tools_served, result)
        self.error = error
        self.local = tools.LocalGateway()

    async def call_tool(self, name, arguments):
        self.calls.append((name, dict(arguments)))
        if self.error is not None:
            raise self.error
        if self.result is not None:
            return self.result
        return text_result(self.local.call(name.removeprefix("cases___"), arguments))


def test_a_run_through_the_gateway_sends_the_code_s_source_under_the_target_prefix(monkeypatch):
    client = GatewayClient()
    opened = use_client(monkeypatch, client)
    model = Scripted([response(evidence_use("node_disk", source="live")), response(report())])
    with tools.GatewayTools(URL, "rl-triage") as gateway:
        trace = agent.run_tool_mode(model, CASE, gateway=gateway)
    assert opened == [(URL, "rl-triage")]
    assert client.calls == [("cases___get_evidence", {"profile": "node_disk", "source": "case:c011"})]
    assert trace.outcome.violation is None
    assert trace.tool_calls[0]["endpoint"] == URL
    assert trace.tools_returned == {"get_evidence:node_disk": tools.LocalGateway().call(
        "get_evidence", {"source": "case:c011", "profile": "node_disk"})["evidence_id"]}


def test_the_brief_8_proposal_tool_on_the_gateway_does_not_stop_the_run(monkeypatch):
    client = GatewayClient(tools_served=SERVED + ["proposal___submit_proposal"])
    use_client(monkeypatch, client)
    model = Scripted([response(evidence_use("node_disk")), response(report())])
    with tools.GatewayTools(URL, "rl-triage") as gateway:
        trace = agent.run_tool_mode(model, CASE, gateway=gateway)
    assert trace.outcome.violation is None
    assert [name for name, _ in client.calls] == ["cases___get_evidence"]


@pytest.mark.parametrize(
    "served",
    [
        [],
        SERVED[:1],
        SERVED + ["cases___delete_namespace"],
        ["live___get_evidence", SERVED[1]],
        SERVED + ["proposal___submit_proposal", "proposal___apply_patch"],
        SERVED[:1] + ["proposal___submit_proposal"],
    ],
)
def test_another_tool_list_stops_before_any_call(monkeypatch, served):
    client = GatewayClient(tools_served=served)
    use_client(monkeypatch, client)
    with pytest.raises(tools.GatewayError, match="serves"):
        tools.GatewayTools(URL).__enter__()
    assert client.calls == []


def test_a_json_rpc_error_ends_the_run_as_gateway(monkeypatch):
    use_client(monkeypatch, GatewayClient(error=GATEWAY_DENIAL))
    model = Scripted([response(evidence_use("node_disk")), response(report())])
    with tools.GatewayTools(URL) as gateway:
        trace = agent.run_tool_mode(model, CASE, gateway=gateway)
    assert (trace.outcome.violation, trace.outcome.final) == ("gateway", policy.ESCALATE)
    assert "-32002" in trace.outcome.detail and len(model.requests) == 1


def test_a_tool_error_result_ends_the_run_and_its_text_is_masked(monkeypatch):
    leaked = "denied for arn:aws:iam::111122223333:role/x"
    use_client(monkeypatch, GatewayClient(result=text_result(leaked, is_error=True)))
    with tools.GatewayTools(URL) as gateway:
        trace = agent.run_tool_mode(Scripted([response(evidence_use("node_disk"))]), CASE, gateway=gateway)
    assert trace.outcome.violation == "gateway"
    assert "111122223333" not in json.dumps(trace.as_dict())


def test_an_error_that_is_not_json_rpc_is_not_hidden(monkeypatch):
    use_client(monkeypatch, GatewayClient(error=ConnectionResetError("reset")))
    with tools.GatewayTools(URL) as gateway, pytest.raises(ConnectionResetError):
        agent.run_tool_mode(Scripted([response(evidence_use("node_disk"))]), CASE, gateway=gateway)


@pytest.mark.parametrize("url", [None, URL.replace("eu-north-1", "eu-west-1")])
def test_a_bad_endpoint_is_refused_before_anything_connects(monkeypatch, url):
    opened = use_client(monkeypatch, GatewayClient())
    with pytest.raises(ValueError):
        tools.GatewayTools(url)
    assert opened == []


# --- python -m agent.local -------------------------------------------------------------------------


def use_model(monkeypatch, turns):
    """The scripted model in place of Bedrock. main() sets AWS_PROFILE; monkeypatch restores it."""
    monkeypatch.setenv("AWS_PROFILE", "before")
    for name in agent.OVERRIDES_PROFILE:  # main() refuses these
        monkeypatch.delenv(name, raising=False)
    model = fake_model.ScriptedModel(turns)
    monkeypatch.setattr("agent.model.build", lambda env: model)
    return model


def disk_run():
    return [fake_model.call("get_evidence", {"profile": "node_disk"}),
            fake_model.report(**report()["toolUse"]["input"])]


def no_model(env):
    raise AssertionError("the command must stop before Bedrock")


def test_main_takes_the_case_number_and_refuses_an_unknown_case(monkeypatch, capsys):
    monkeypatch.setattr("agent.model.build", no_model)
    with pytest.raises(SystemExit) as stop:
        agent.main(["--case", "c999"])
    assert stop.value.code == 2 and "no case 'c999'" in capsys.readouterr().err


def test_main_without_an_endpoint_exits_2(monkeypatch, capsys):
    monkeypatch.delenv(mcp_client.ENDPOINT_ENV, raising=False)
    monkeypatch.setattr("agent.model.build", no_model)
    with pytest.raises(SystemExit) as stop:
        agent.main(["--case", "c011", "--endpoint", ""])
    assert stop.value.code == 2 and "no endpoint" in capsys.readouterr().err


def test_main_runs_case_c011_through_the_gateway_and_prints_the_run_log(monkeypatch, capsys):
    client = GatewayClient()
    use_client(monkeypatch, client)
    use_model(monkeypatch, disk_run())
    assert agent.main(["--case", "c011", "--endpoint", URL]) == 0
    assert os.environ["AWS_PROFILE"] == "rl-triage"
    printed = json.loads(capsys.readouterr().out)
    assert printed["alert"] == "NodeFilesystemAlmostFull" and printed["triage"]["outcome"]["violation"] is None
    assert [(c["tool"], c["endpoint"]) for c in printed["tool_calls"]] == [("get_evidence", URL)]
    assert client.calls[0][1]["source"] == "case:c011"


def test_save_writes_the_run_log_masked_and_as_its_own_masked_form(monkeypatch, capsys, tmp_path):
    use_client(monkeypatch, GatewayClient())
    use_model(monkeypatch, disk_run())
    monkeypatch.setattr(mcp_client, "RESULTS", tmp_path)
    assert agent.main(["--case", "disk-01", "--endpoint", URL, "--save"]) == 0
    [path] = tmp_path.glob("agent-c011-*.json")
    text = path.read_text(encoding="utf-8")
    saved = json.loads(text)
    assert saved["case"] == "c011" and saved["profile"] == "rl-triage" and saved["schema_2_problems"] == []
    assert saved["tool_calls"][0]["endpoint"] == URL.replace("abcde12345", "<suffix>")
    assert saved["usage"] == {"input": 200, "output": 40} and "token" not in text
    assert [step["tool_uses"] for step in saved["steps"]] == [["get_evidence"], ["report_triage"]]
    assert "abcde12345" not in text and mcp_client.mask(text) == text
    assert "saved " in capsys.readouterr().err

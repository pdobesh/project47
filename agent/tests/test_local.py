"""agent.local on the core: a local run gives the same answer as a run on the Runtime (decision A3)."""

from __future__ import annotations

import contextlib
import json

import pytest

pytest.importorskip("strands", reason="the agent packages are not in requirements-ci.txt")
pytest.importorskip("bedrock_agentcore", reason="the agent packages are not in requirements-ci.txt")

from agent import local, model, prompts, runtime_app, tools  # noqa: E402
from agent.corpus import CASES_DIR, case_entry  # noqa: E402
from agent.tests import fakes  # noqa: E402
from agent.tests.fake_model import ScriptedModel, call, report  # noqa: E402
from rl_common.errors import error_body  # noqa: E402

ENTRY = case_entry(CASES_DIR / "disk-01")
READ = call("get_evidence", {"profile": "node_disk", "source": "case:c999"})
REPORT = report(**fakes.report()["toolUse"]["input"])


class Gateway:
    """Answers as the local tools do, whatever the source, so both entry points get the same texts."""

    endpoint = "fake"

    def __init__(self, answer=None, fail=False):
        self.answer, self.fail, self.sources = answer, fail, []

    def __enter__(self):
        if self.fail:
            raise RuntimeError("connection refused at 111122223333")
        return self

    def __exit__(self, *exc_info):
        return None

    def call(self, tool, arguments):
        self.sources.append(arguments["source"])
        return self.answer or tools.LocalGateway().call(tool, {**arguments, "source": ENTRY.source})


@pytest.mark.parametrize(("script", "options", "reason"), [
    ([READ, REPORT], {}, None),
    ([REPORT], {}, "evidence_id"),
    ([READ] * 3, {}, "loop_detected"),
    ([call("run_shell", {"command": "ls"})], {}, "unknown_tool"),
    ([READ], {"answer": error_body("agent disabled")}, "agent_disabled"),
    ([READ], {"answer": {"neither": "a result nor an error"}}, "gateway_error"),
    ([], {"fail": True}, "gateway_error"),
])  # fmt: skip
def test_both_entry_points_give_the_same_answer(monkeypatch, script, options, reason):
    monkeypatch.setattr(model, "build", lambda env: ScriptedModel(script))
    here, there = Gateway(**options), Gateway(**options)
    monkeypatch.setattr(tools, "GatewayTools", lambda *args, **kwargs: there)
    env = {"RL_MODEL_ID": local.MODEL_ID, "RL_REGION": local.REGION, "RL_PROMPT_HASH": prompts.prompt_hash()}
    at_home, live = local.run_case(ENTRY, here), runtime_app.triage(ENTRY.alert, env)
    assert at_home["triage"]["outcome"]["violation"] == reason
    assert (set(here.sources), set(there.sources)) in [({ENTRY.source}, {"live"}), (set(), set())]
    for answer in (at_home, live):
        for item in answer["tool_calls"]:
            del item["arguments"]["source"]
    assert at_home == live


def test_the_model_and_the_region_are_those_of_a_release(monkeypatch):
    seen = []
    monkeypatch.setattr(model, "build", lambda env: seen.append(model.settings(env)) or ScriptedModel([READ, REPORT]))
    local.run_case(ENTRY, contextlib.nullcontext(tools.LocalGateway()))
    assert seen == [model.Settings("amazon.nova-lite-v1:0", "eu-north-1")]


def test_record_writes_the_record_with_the_responses(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("AWS_PROFILE", "before")
    monkeypatch.setattr(model, "build", lambda env: ScriptedModel([READ, REPORT]))
    command = ["--case", "c011", "--tools", "local", "--record", str(tmp_path / "run")]
    assert local.main(command) == 0
    names = {path.relative_to(tmp_path / "run").as_posix() for path in (tmp_path / "run").rglob("*.json")}
    assert names == {"evidence.json", "proposal.json", "meta.json", "responses/turn1.json", "responses/turn2.json"}
    assert "responses" not in json.loads(capsys.readouterr().out)
    with pytest.raises(SystemExit):  # the folder exists: refused before the model is built
        local.main(command)


@pytest.mark.parametrize("options", [
    ["--mode", "tool"], ["--single-shot"], ["--allow-prompt-drift"],
    ["--replay", "x", "--save"], ["--replay", "x", "--record", "y"], ["--replay", "x", "--tools", "gateway"],
])  # fmt: skip
def test_options_of_the_other_kind_of_run_are_refused(monkeypatch, options):
    monkeypatch.setattr(model, "build", lambda env: pytest.fail("model built"))
    with pytest.raises(SystemExit) as stop:
        local.main(["--case", "c011", *options])
    assert stop.value.code == 2

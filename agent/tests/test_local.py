"""agent.local on the core: a local run returns the same contract as a run on the Runtime (decision A3,
acceptance check 1 of PLAN.md section 9), with a scripted model and no AWS."""

from __future__ import annotations

import contextlib
import json

import pytest

pytest.importorskip("strands", reason="the agent packages are not in requirements-ci.txt")
pytest.importorskip("bedrock_agentcore", reason="the agent packages are not in requirements-ci.txt")

from agent import local, mcp_client, model, prompts, record, runtime_app, tools  # noqa: E402
from agent.corpus import CASES_DIR, case_entry  # noqa: E402
from agent.tests import fakes  # noqa: E402
from agent.tests.fake_model import ScriptedModel, call, report  # noqa: E402
from rl_common import policy, schema  # noqa: E402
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


CONTRACT = {"mode", "release", "prompt_hash", "model_id", "region", "alert", "triage", "tool_calls", "responses"}


def answer_with(**fields):
    return report(**fakes.report(**fields)["toolUse"]["input"])


def broken(index):
    raise RuntimeError("the service quotes the prompt")


@pytest.fixture(autouse=True)
def no_static_keys(monkeypatch):
    """main() refuses these; the shell that runs the tests may have them."""
    for name in local.OVERRIDES_PROFILE:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def release(monkeypatch):
    """The environment of the Runtime, with the values a local run takes from the code."""
    env = {"RL_MODEL_ID": local.MODEL_ID, "RL_REGION": local.REGION, "RL_PROMPT_HASH": prompts.prompt_hash()}
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("RL_RELEASE", raising=False)  # a local run is no release


def on_the_runtime(monkeypatch, gateway) -> dict:
    """The request as the caller of the Runtime sends it, and the answer as it arrives: as JSON."""
    monkeypatch.setattr(tools, "GatewayTools", lambda *args, **kwargs: gateway)
    return json.loads(json.dumps(runtime_app.invoke({"mode": "triage", "alert": ENTRY.alert})))


def without_source(answer: dict) -> dict:
    """`source` is the one argument that differs: the code sets the case here and `live` there."""
    for item in answer["tool_calls"]:
        del item["arguments"]["source"]
    return answer


@pytest.mark.parametrize(("script", "options", "reason"), [
    ([READ, REPORT], {}, None),
    ([READ, answer_with(confidence=0.1)], {}, "low_confidence"),
    ([REPORT], {}, "evidence_id"),
    ([READ, answer_with(confidence="0.9"), answer_with(confidence="0.9")], {}, "structured_output"),
    ([READ] * 3, {}, "loop_detected"),
    ([call("run_shell", {"command": "ls"})], {}, "unknown_tool"),
    (broken, {}, "model_error"),
    ([READ], {"answer": error_body("agent disabled")}, "agent_disabled"),
    ([READ], {"answer": {"neither": "a result nor an error"}}, "gateway_error"),
    ([], {"fail": True}, "gateway_error"),
])  # fmt: skip
def test_both_entry_points_return_the_same_contract(monkeypatch, tmp_path, release, script, options, reason):
    monkeypatch.setattr(model, "build", lambda env: ScriptedModel(script))
    here, there = Gateway(**options), Gateway(**options)
    at_home = json.loads(json.dumps(local.run_case(ENTRY, here)))
    live = on_the_runtime(monkeypatch, there)
    assert set(at_home) == set(live) == CONTRACT
    assert (set(here.sources), set(there.sources)) in [({ENTRY.source}, {"live"}), (set(), set())]
    assert without_source(at_home) == without_source(live)

    outcome = live["triage"]["outcome"]  # schema-valid or an escalation
    assert outcome["violation"] == reason
    if reason is None:
        assert schema.problems(outcome["proposal"]) == []
    else:
        assert outcome["final"] == policy.ESCALATE

    folders = [record.write(run, tmp_path, name) for name, run in (("local", at_home), ("runtime", live))]
    files = [{p.relative_to(f).as_posix(): p.read_text(encoding="utf-8") for p in f.rglob("*.json")} for f in folders]
    assert files[0] == files[1]


def test_the_command_prints_the_answer_of_the_runtime_without_the_responses(monkeypatch, release, capsys):
    monkeypatch.setenv("AWS_PROFILE", "before")  # main() sets it, monkeypatch puts it back
    monkeypatch.setattr(model, "build", lambda env: ScriptedModel([READ, REPORT]))
    assert local.main(["--case", "disk-01", "--tools", "local"]) == 0
    printed = json.loads(capsys.readouterr().out)
    live = on_the_runtime(monkeypatch, Gateway())
    assert printed.pop("cost_usd") is not None
    del live["responses"]
    for item in [*printed["tool_calls"], *live["tool_calls"]]:
        del item["endpoint"]  # "local" against the gateway's
    assert without_source(printed) == without_source(live)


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


@pytest.mark.parametrize("name", local.OVERRIDES_PROFILE)
def test_a_credential_that_would_win_over_the_profile_is_refused(monkeypatch, capsys, name):
    monkeypatch.setenv("AWS_PROFILE", "before")
    monkeypatch.setenv(name, "not-a-real-value")
    monkeypatch.setattr(model, "build", lambda env: pytest.fail("model built"))
    with pytest.raises(SystemExit) as stop:
        local.main(["--case", "c011", "--tools", "local"])
    error = capsys.readouterr().err
    assert stop.value.code == 2 and name in error and "not-a-real-value" not in error


@pytest.mark.parametrize("name", ["two words", ".hidden", "x" * 65])
def test_record_refuses_a_folder_without_a_plain_name(monkeypatch, tmp_path, capsys, name):
    monkeypatch.setattr(model, "build", lambda env: pytest.fail("model built"))
    with pytest.raises(SystemExit) as stop:
        local.main(["--case", "c011", "--tools", "local", "--record", str(tmp_path / name)])
    assert stop.value.code == 2 and "plain name" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_save_after_a_gateway_error_writes_the_run_log_of_the_escalation(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("AWS_PROFILE", "before")
    monkeypatch.setattr(model, "build", lambda env: ScriptedModel([READ, REPORT]))
    monkeypatch.setattr(tools, "GatewayTools", lambda *args, **kwargs: Gateway(fail=True))
    monkeypatch.setattr(mcp_client, "RESULTS", tmp_path)
    assert local.main(["--case", "c011", "--save"]) == 0
    [path] = tmp_path.glob("agent-c011-*.json")
    text = path.read_text(encoding="utf-8")
    saved = json.loads(text)
    assert saved["outcome"]["violation"] == "gateway_error" and saved["outcome"]["final"] == policy.ESCALATE
    assert saved["steps"] == saved["tool_calls"] == [] and saved["schema_2_problems"] is None
    assert saved["usage"] == {"input": 0, "output": 0}
    assert "111122223333" not in text + capsys.readouterr().out  # the exception's message stays out


@pytest.mark.parametrize("options", [
    ["--mode", "tool"], ["--single-shot"], ["--allow-prompt-drift"],
    ["--replay", "x", "--save"], ["--replay", "x", "--record", "y"], ["--replay", "x", "--tools", "gateway"],
])  # fmt: skip
def test_options_of_the_other_kind_of_run_are_refused(monkeypatch, options):
    monkeypatch.setattr(model, "build", lambda env: pytest.fail("model built"))
    with pytest.raises(SystemExit) as stop:
        local.main(["--case", "c011", *options])
    assert stop.value.code == 2

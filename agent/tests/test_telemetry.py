"""agent.telemetry: nothing but the allow-list leaves the agent (PLAN.md, decisions O1 to O3).

The first part starts the agent as the Runtime does, in a process of its own (telemetry_child.py), and
reads everything that process writes. The second part checks each layer and each rule alone. The JSON
line of a run is tested with the entry point, in test_runtime_app.py.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import threading
import types
from pathlib import Path

import pytest

pytest.importorskip("strands", reason="the agent packages are not in requirements-ci.txt")
pytest.importorskip("amazon.opentelemetry.distro", reason="the agent packages are not in requirements-ci.txt")

from opentelemetry import trace  # noqa: E402
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider  # noqa: E402
from opentelemetry.sdk.trace.export import SimpleSpanProcessor  # noqa: E402
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter  # noqa: E402

from agent import core, mcp_client, output, selfcheck, telemetry, tools  # noqa: E402
from agent.limits import ANSWER_REASONS, REASONS  # noqa: E402
from agent.tests.fake_model import ScriptedModel, Tools, call, report  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
CHILD = REPO / "agent" / "tests" / "telemetry_child.py"
CANARIES = {f"CANARY-{word}" for word in ("PROMPT", "EVIDENCE", "THINKING", "ANSWER", "TOOL", "INPUT", "ERROR")}
STAMP = {"gen_ai.agent.version": "2026.12.22-9", "rl.prompt_hash": "0123abcd"}
CHILD_ENV = {
    # What makes the AWS distribution take the same path as in the Runtime, with exporters that write to stdout.
    "AGENT_OBSERVABILITY_ENABLED": "true", "OTEL_PYTHON_DISTRO": "aws_distro", "OTEL_PYTHON_CONFIGURATOR": "aws_configurator",
    "OTEL_TRACES_EXPORTER": "console", "OTEL_LOGS_EXPORTER": "console", "OTEL_METRICS_EXPORTER": "console",
    "RL_MODEL_ID": "amazon.nova-lite-v1:0", "RL_REGION": "eu-north-1",
    "RL_RELEASE": STAMP["gen_ai.agent.version"], "RL_PROMPT_HASH": STAMP["rl.prompt_hash"],
    "PYTHONUTF8": "1",
}  # fmt: skip


def found_canaries(text: str) -> set[str]:
    return set(re.findall(r"CANARY-[A-Z]+", text))


# --- the agent as the Runtime starts it -------------------------------------------------------------


def documents(text: str) -> list[dict]:
    """Every JSON object in the output, in order."""
    decoder, found, at = json.JSONDecoder(), [], text.find("{")
    while at != -1:
        try:
            document, at = decoder.raw_decode(text, at)
            found.append(document)
        except ValueError:
            at += 1
        at = text.find("{", at)
    return found


@pytest.fixture(scope="module")
def processes():
    """stdout and stderr of the child with the filter and, as the control, without it."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("AWS_", "OTEL_", "RL_"))} | CHILD_ENV
    running = {
        mode: subprocess.Popen([sys.executable, str(CHILD), mode], cwd=REPO, env=env, encoding="utf-8",
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        for mode in ("filter", "control")
    }  # fmt: skip
    ended = {}
    for mode, process in running.items():
        try:
            out, err = process.communicate(timeout=180)
        finally:
            process.kill()
        assert process.returncode == 0, (mode, err[-3000:])
        ended[mode] = types.SimpleNamespace(out=out, err=err, documents=documents(out))
    return ended


@pytest.fixture(scope="module")
def spans(processes):
    return [d for d in processes["filter"].documents if "context" in d and "attributes" in d]


def test_without_the_filter_every_canary_gets_out(processes):
    control = processes["control"]
    assert found_canaries(control.out + control.err) == CANARIES
    assert '"resource_metrics"' in control.out


def test_with_the_filter_nothing_of_the_content_gets_out(processes):
    filtered = processes["filter"]
    assert "CANARY" not in filtered.out + filtered.err
    summaries = {mode: next(d for d in process.documents if "reasons" in d) for mode, process in processes.items()}
    assert summaries["filter"]["reasons"] == summaries["control"]["reasons"]  # the runs went the same way in both


def test_every_layer_is_in_place(processes):
    """One layer can hide that another one is missing, so each leaves its own trace."""
    filtered = processes["filter"]
    summary = next(d for d in filtered.documents if "reasons" in d)
    assert summary["switches"] == telemetry.CAPTURE_OFF
    assert '"resource_metrics"' not in filtered.out  # OpenTelemetry metrics
    assert "message withheld" in filtered.err and "message withheld" not in filtered.out  # stdout: OpenTelemetry logs


def test_the_spans_carry_the_allow_list_and_nothing_else(spans):
    assert {s["resource"]["attributes"]["telemetry.auto.version"][-4:] for s in spans} == {"-aws"}  # the real distribution
    assert {s["name"] for s in spans} == {
        "POST /invocations", "invoke_agent Strands Agents", "execute_event_loop_cycle", "chat", "chat amazon.nova-lite-v1:0",
        "execute_tool get_evidence", "execute_tool report_triage",
    }  # fmt: skip
    for span in spans:
        assert set(span["attributes"]) <= telemetry.SPAN_ATTRIBUTES | set(STAMP)
        assert span["events"] == [] and span["links"] == [] and set(span["status"]) == {"status_code"}


def test_the_spans_carry_token_usage_release_prompt_hash_and_session(spans):
    agent = next(s for s in spans if s["name"].startswith("invoke_agent"))["attributes"]
    assert (agent["gen_ai.usage.input_tokens"], agent["gen_ai.usage.output_tokens"], agent["gen_ai.usage.total_tokens"]) == (2000, 100, 2100)
    for span in spans:
        assert STAMP.items() <= span["attributes"].items()
        assert span["attributes"]["session.id"].startswith("rl-triage-test-")


def test_the_spans_of_a_run_are_exported_before_its_answer(processes):
    """The caller stops the session as soon as it has the answer."""
    out = processes["filter"].out
    assert 0 < out.rindex('"name": "invoke_agent Strands Agents"') < out.index('"reasons"')


def test_every_run_writes_one_json_line_for_the_metrics(processes):
    lines = [json.loads(line) for line in processes["filter"].out.splitlines() if "tokens_total" in line]
    release = STAMP["gen_ai.agent.version"]
    assert lines == [
        {"tokens_total": 2100, "tool_errors": 0, "escalated": False, "limit": None, "agent_version": release},
        {"tokens_total": 120, "tool_errors": 0, "escalated": True, "limit": "unknown_tool", "agent_version": release},
        {"tokens_total": 240, "tool_errors": 0, "escalated": True, "limit": "malformed_tool_call", "agent_version": release},
        {"tokens_total": 0, "tool_errors": 0, "escalated": True, "limit": "model_error", "agent_version": release},
    ]


def test_the_log_keeps_known_messages_and_says_where_others_were_withheld(processes):
    err = processes["filter"].err
    assert err.count('"message": "Invocation completed successfully') == 4
    assert re.search(r"WARNING \[strands\.event_loop\.streaming\].* - message withheld \(streaming\.py:\d+\)", err)


# --- each layer alone -------------------------------------------------------------------------------


@pytest.fixture
def exported(monkeypatch):
    """One run with Strands' tracer on a provider of its own. Returns the canaries each exporter saw."""
    from strands.telemetry import tracer as strands_tracer

    def run(**wrappers):
        provider = TracerProvider(shutdown_on_exit=False)
        exporters = {name: InMemorySpanExporter() for name in wrappers}
        for name, wrap in wrappers.items():
            provider.add_span_processor(wrap(SimpleSpanProcessor(exporters[name])))
        tracer = strands_tracer.Tracer()  # reads the content switch
        tracer.tracer_provider, tracer.tracer = provider, provider.get_tracer("strands")
        monkeypatch.setattr(strands_tracer, "_tracer_instance", tracer)
        answer = report(root_cause="unknown", confidence=0.1, evidence_ids=[], action_class="escalate", runbook_step=None,
                        revert_commit=None, summary="CANARY-ANSWER")  # fmt: skip
        model = ScriptedModel([call("read_evidence", {"name": "CANARY-EVIDENCE"}), answer])
        core.run_triage("NodeFilesystemAlmostFull", Tools().all(), model, "CANARY-PROMPT")
        texts = {name: "".join(s.to_json() for s in exporter.get_finished_spans()) for name, exporter in exporters.items()}
        assert all("invoke_agent" in text for text in texts.values())
        return {name: found_canaries(text) for name, text in texts.items()}

    for name in telemetry.CAPTURE_OFF:
        monkeypatch.delenv(name, raising=False)
    return run


def test_the_filter_alone_keeps_the_content_inside(exported):
    found = exported(raw=lambda p: p, filtered=lambda p: telemetry.SpanFilter([p], STAMP))
    assert found == {"raw": {"CANARY-PROMPT", "CANARY-EVIDENCE", "CANARY-ANSWER"}, "filtered": set()}


def test_the_content_switches_alone_keep_the_content_inside(exported, monkeypatch):
    for name, value in telemetry.CAPTURE_OFF.items():
        monkeypatch.setenv(name, value)
    assert exported(raw=lambda p: p) == {"raw": set()}


# --- the rules --------------------------------------------------------------------------------------


def filtered_span(name="chat", attributes=None, error=None, before=()):
    """A span as an exporter behind the filter gets it."""
    exporter, provider = InMemorySpanExporter(), TracerProvider(shutdown_on_exit=False)
    provider.add_span_processor(telemetry.SpanFilter([*before, SimpleSpanProcessor(exporter)], STAMP))
    tracer = provider.get_tracer("test")
    link = trace.Link(tracer.start_span("other work").get_span_context(), {"text": "CANARY-LINK"})
    try:
        with tracer.start_as_current_span(name, attributes=attributes, links=[link]) as span:
            span.add_event("message", {"content": "CANARY-EVENT"})
            if error:
                raise error
    except RuntimeError:
        pass
    (result,) = exporter.get_finished_spans()
    return result


def test_only_listed_attributes_pass_and_events_links_and_status_text_never_do():
    span = filtered_span(attributes={"gen_ai.request.model": "m", "gen_ai.input.messages": "CANARY", "new.name": "CANARY"},
                         error=RuntimeError("CANARY"))  # fmt: skip
    assert dict(span.attributes) == {"gen_ai.request.model": "m", **STAMP}
    assert (len(span.events), len(span.links), span.status.description) == (0, 0, None)
    assert span.status.status_code is trace.StatusCode.ERROR
    assert "CANARY" not in span.to_json()


@pytest.mark.parametrize("name", ["execute_tool rm -rf", "MCP send tools/call cases___CANARY", "chat CANARY words", "CANARY", "chat\nCANARY"])
def test_a_name_the_code_does_not_know_becomes_other(name):
    assert filtered_span(name).name == "other"
    assert filtered_span(attributes={"gen_ai.tool.name": name}).attributes["gen_ai.tool.name"] == "other"


def test_the_names_of_all_tools_in_the_code_are_known():
    gateway = [name for target in ("cases", "live") for name in mcp_client.expected_tools(target=target)] + list(mcp_client.OPTIONAL_TOOLS)
    rows = [f"{row['gateway']}___{row['tool']}" for row in selfcheck.ROWS]
    for name in [*tools.gateway_tool_names(), output.OUTPUT_TOOL, *gateway, *rows]:
        assert telemetry.TOOL.fullmatch(name), name
        assert telemetry.SPAN_NAME.fullmatch(f"execute_tool {name}") and telemetry.SPAN_NAME.fullmatch(f"MCP send tools/call {name}")


def test_a_processor_in_front_still_corrects_the_span_for_the_next_one():
    """The distribution's first processor changes the kind of a finished span; the exporters come after it."""

    class Front(SpanProcessor):
        def on_start(self, span, parent_context=None):
            span.set_attribute("session.id", "s-1")

        def on_end(self, span):
            span._kind = trace.SpanKind.CLIENT

    span = filtered_span(before=[Front()])
    assert span.kind is trace.SpanKind.CLIENT and span.attributes["session.id"] == "s-1"


def record(name, message, *args, error=None):
    exc_info = (type(error), error, None) if error else None
    return telemetry.allowed_record(logging.LogRecord(name, logging.ERROR, "/x/module.py", 7, message, args, exc_info))


def test_a_log_message_passes_only_from_its_logger_with_its_template():
    assert record("bedrock_agentcore.app", "Invocation completed successfully (%.3fs)", 1.5).getMessage() == "Invocation completed successfully (1.500s)"
    for name, message, args in [
        ("bedrock_agentcore.app", "HTTP %d (%.3fs): %s", (500, 1.0, "CANARY")),
        ("strands.agent", "Invocation completed successfully (%.3fs)", (1.0,)),
        ("bedrock_agentcore.app", "Invocation completed successfully (CANARY)", ()),
        ("x", RuntimeError("CANARY"), ()),
        ("x", ["CANARY"], ()),
    ]:
        assert record(name, message, *args).getMessage() == "message withheld (module.py:7)"


def test_an_exception_leaves_its_type_and_no_text_or_traceback():
    for name, message, expected in [
        ("bedrock_agentcore.app", "Invocation failed (%.3fs)", "Invocation failed (1.000s) [ValueError]"),
        ("asyncio", "Task %s", "message withheld (module.py:7) [ValueError]"),
    ]:
        result = record(name, message, 1.0, error=ValueError("CANARY"))
        assert result.getMessage() == expected
        assert (result.exc_info, result.exc_text, result.stack_info) == (None, None, None)


def test_install_raises_when_the_sdk_keeps_its_processors_elsewhere(monkeypatch):
    """The agent must not start with a filter that filters nothing."""
    provider = TracerProvider(shutdown_on_exit=False)
    provider._active_span_processor = types.SimpleNamespace(_lock=threading.Lock())
    monkeypatch.setattr(trace, "get_tracer_provider", lambda: provider)
    for name in telemetry.CAPTURE_OFF:
        monkeypatch.setenv(name, "")  # install() sets them; this restores them afterwards
    factory = logging.getLogRecordFactory()
    with pytest.raises(AttributeError):
        telemetry.install()
    assert logging.getLogRecordFactory() is factory


def test_the_reasons_of_the_answer_check_are_reasons():
    assert set(ANSWER_REASONS) < set(REASONS)

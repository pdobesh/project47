"""What leaves the agent as telemetry: an allow-list (PLAN.md, decisions O1 to O3).

In the Runtime, opentelemetry-instrument sets up the AWS distribution of OpenTelemetry before
runtime_app.py starts. With its defaults the system prompt, the evidence and the model's answers go to
CloudWatch: Strands writes them into span events, the exporter moves them into log records, and the
botocore instrumentation logs the messages of every model call. Library messages from INFO up, some of
which quote tool input or an exception, go to stderr, and stderr is the log group.

install() runs after that set-up and before the first request. From then on:

    spans            carry SPAN_ATTRIBUTES, the release and the prompt hash (O1). No events, no links, no
                     status text. A tool name or a span name the code does not know becomes "other": a
                     model can ask for a tool that does not exist, and then the name is model output.
    OTel logs,       are not exported. The same log lines are on stderr, and the metrics come from the
    OTel metrics     run line.
    Python logging   keeps a message whose logger and template are in LOG_MESSAGES. Any other message from
                     WARNING up says only where it was logged; below WARNING it is dropped. An exception
                     leaves its type, never its text or its traceback.

log_run() writes the one JSON line per triage run that the metric filters of
infra/modules/agent-runtime/observability.tf read (O3). Importing this module changes nothing (A10).
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import threading
from collections.abc import Mapping, Sequence

from opentelemetry import _logs, metrics, trace
from opentelemetry.sdk._logs import LoggerProvider
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.trace import ReadableSpan, SpanProcessor, TracerProvider

from agent.limits import ANSWER_REASONS

# Content capture off at the source, where a library has a switch; the distribution switches it on. Strands
# reads its variable when the first agent is created, the botocore instrumentation at every model call.
CAPTURE_OFF = {
    "OTEL_SEMCONV_STABILITY_OPT_IN": "gen_ai_unredacted_attributes=",  # Strands: the list of exceptions is empty
    "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT": "false",
}
SPAN_ATTRIBUTES = frozenset({
    "session.id",
    "gen_ai.operation.name", "gen_ai.system", "gen_ai.agent.name",
    "gen_ai.request.model", "gen_ai.request.max_tokens", "gen_ai.request.temperature",
    "gen_ai.response.finish_reasons",
    "gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens", "gen_ai.usage.total_tokens",
    "gen_ai.server.request.duration",
    "gen_ai.tool.name", "gen_ai.tool.status",
    "mcp.method.name", "rpc.system", "rpc.service", "rpc.method", "http.status_code", "retry_attempts", "error.type",
})  # fmt: skip
TOOL = re.compile(r"(?:(?:cases|live|proposal)___)?(?:get_evidence|get_runbook|submit_proposal|report_triage)")
SPAN_NAME = re.compile(
    r"POST /invocations|GET /ping|invoke_agent Strands Agents|execute_event_loop_cycle"
    r"|chat(?: [a-z0-9-]+\.[A-Za-z0-9.:-]+)?"
    r"|mcp\.session|MCP send (?:initialize|notifications/initialized|tools/list)"
    rf"|(?:execute_tool|MCP send tools/call) {TOOL.pattern}"
)
OTHER = "other"
UNCAUGHT = "uncaught exception outside a request"
LOG_MESSAGES = frozenset({
    ("bedrock_agentcore.app", "Invocation completed successfully (%.3fs)"),
    ("bedrock_agentcore.app", "Invocation failed (%.3fs)"),
    ("httpx2", 'HTTP Request: %s %s "%s %d %s"'),  # method, gateway URL, HTTP version, status code, reason
    ("opentelemetry.instrumentation.instrumentor", "Attempting to instrument while already instrumented"),
    (__name__, UNCAUGHT),
})  # fmt: skip


def install() -> None:
    """Close every other way out. runtime_app.py calls this once, before the server starts.

    Tracers already hold the SDK's chain of span processors and nothing public replaces it, so this
    reaches into the SDK. Should a new version look different, the line that reads the chain raises and
    the agent does not start: without the filter it must not run. agent/tests/test_telemetry.py starts
    the agent with the real distribution, so CI sees that before a release does."""
    os.environ.update(CAPTURE_OFF)
    release = {"gen_ai.agent.version": os.environ.get("RL_RELEASE"), "rl.prompt_hash": os.environ.get("RL_PROMPT_HASH")}
    stamp = {key: value for key, value in release.items() if value}
    # A provider that is not the SDK's exports nothing: then there is nothing to filter.
    tracing = trace.get_tracer_provider()
    if isinstance(tracing, TracerProvider):
        spans = tracing._active_span_processor
        with spans._lock:
            spans._span_processors = (SpanFilter(spans._span_processors, stamp),)
    logs = _logs.get_logger_provider()
    if isinstance(logs, LoggerProvider):
        records = logs._multi_log_record_processor
        with records._lock:
            records._log_record_processors = records._log_record_processors[:0]  # read first: raises if it moved
    meters = metrics.get_meter_provider()
    if isinstance(meters, MeterProvider):
        meters.shutdown()
    _filter_logging()


class SpanFilter(SpanProcessor):
    """Stands in for the span processors it is given. They get allowed_span() of every finished span."""

    def __init__(self, processors: Sequence[SpanProcessor], stamp: Mapping[str, str]):
        self._processors = tuple(processors)
        self._stamp = dict(stamp)

    def on_start(self, span, parent_context=None) -> None:
        for processor in self._processors:  # one of them puts session.id on the span
            processor.on_start(span, parent_context)

    def on_end(self, span: ReadableSpan) -> None:
        clean = allowed_span(span, self._stamp)
        for processor in self._processors:  # the same object for all: one corrects its kind for the next ones
            processor.on_end(clean)

    def shutdown(self) -> None:
        for processor in self._processors:
            processor.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return all([processor.force_flush(timeout_millis) for processor in self._processors])


def allowed_span(span: ReadableSpan, stamp: Mapping[str, str]) -> ReadableSpan:
    """A new span with what may leave. Built from the allowed parts, so a new part of a span stays out."""
    attributes = {key: value for key, value in (span.attributes or {}).items() if key in SPAN_ATTRIBUTES}
    if "gen_ai.tool.name" in attributes and not TOOL.fullmatch(str(attributes["gen_ai.tool.name"])):
        attributes["gen_ai.tool.name"] = OTHER
    return ReadableSpan(
        name=span.name if SPAN_NAME.fullmatch(span.name) else OTHER,
        context=span.context,
        parent=span.parent,
        resource=span.resource,
        attributes={**attributes, **stamp},
        kind=span.kind,
        status=trace.Status(span.status.status_code),  # the description quotes the exception
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )


def _filter_logging() -> None:
    """Filter where records are made, not in a handler: uvicorn adds its handlers later."""
    make = logging.getLogRecordFactory()
    logging.setLogRecordFactory(lambda *args, **kwargs: allowed_record(make(*args, **kwargs)))
    logging.captureWarnings(True)  # a warning of Pydantic quotes the value; as a log record it is filtered
    logging.getLogger().setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.INFO)
    logging.getLogger("opentelemetry.sdk.metrics").setLevel(logging.ERROR)  # warns that the meters are shut down
    threading.excepthook = sys.unraisablehook = _uncaught


def allowed_record(record: logging.LogRecord) -> logging.LogRecord:
    """The same record without anything that is not on the allow-list."""
    if not isinstance(record.msg, str) or (record.name, record.msg) not in LOG_MESSAGES:
        record.msg, record.args = "message withheld (%s:%d)", (record.filename, record.lineno)
    if record.exc_info and record.exc_info[0]:
        record.msg += f" [{record.exc_info[0].__name__}]"
    record.exc_info = record.exc_text = record.stack_info = None
    return record


def _uncaught(error) -> None:
    """For threading.excepthook and sys.unraisablehook, which would print the text and the traceback."""
    logging.getLogger(__name__).error(UNCAUGHT, exc_info=(error.exc_type, error.exc_value, error.exc_traceback))


def log_run(record: Mapping, tool_calls: Sequence[Mapping], release: str | None) -> None:
    """One JSON line on stdout for one triage run (O3).

    record        the run as recorded: agent.core.Triage.as_dict(), or its outcome alone when the gateway failed
    tool_errors   tool calls answered with an error, plus one for a gateway that gave no usable answer
    limit         the reason code (agent.limits.REASONS) of what stopped the run before its answer was
                  checked, else null
    """
    outcome = record["outcome"]
    reason = outcome["violation"]
    line = {
        "tokens_total": record.get("total_tokens", 0),
        "tool_errors": sum("error" in call for call in tool_calls) + (reason == "gateway_error"),
        "escalated": outcome["final"]["action_class"] == "escalate",
        "limit": None if reason in ANSWER_REASONS else reason,
        "agent_version": release,
    }
    print(json.dumps(line), flush=True)


def flush() -> None:
    """Export the finished spans now. The caller stops the session as soon as it has the answer, and the
    spans that still wait for the next batch would be lost with it."""
    provider = trace.get_tracer_provider()
    if isinstance(provider, TracerProvider):
        provider.force_flush()

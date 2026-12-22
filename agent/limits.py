"""Limits of one triage run and the hook that enforces those Strands has no option for (decision A4).

Strands' own request limits, checked before each model turn:
    turns 6, total_tokens 40 000, structured_output_attempts 2
    -> stop_reason limit_turns, limit_total_tokens, limit_structured_output_attempts.
The token limit is soft: a run can pass it by one turn, bounded by max_tokens and the evidence cut.

Guard, a hook provider, adds the rest. It checks before every model call and before every tool call,
and stops the run with Agent.cancel(); a tool call it refuses never runs (cancel_tool):
    tool calls     the 9th tool call is refused (the output tool report_triage does not count)
    loop           the same tool with the same canonical JSON input, the third time
    malformed      input that does not match the tool's input schema: the first one gets one
                   repair turn (the model sees why), the second ends the run; every one is counted.
                   An answer that Strands refuses is counted too; structured_output_attempts above
                   says how often the model may send it.
                   Strands turns input that is not JSON into {}, which fails only on a required
                   field, so core.check_tools refuses tools without one
    unknown tool   a tool name the agent was not given
    wall clock     90 s since the run started, from an injectable clock; core.py also starts a
                   timer, because a model call that hangs reaches no hook
    agent disabled a tool answered the error "agent disabled" (kill switch, decision K1)

Every limit ends the run as escalate with its reason code (REASONS). The guard keeps the evidence
IDs that tools returned, so the answer check can tell a cited ID from an invented one (S2). It never
keeps evidence text, tool input or model output.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass

from rl_common import errors

# Every reason a run ends as escalate. The first group comes from limits, the second from the answer
# check (agent.answer.finalize and rl_common.policy).
REASONS = {
    "limit_turns": "6 model turns",
    "limit_total_tokens": "40 000 tokens in total",
    "limit_tool_calls": "8 tool calls",
    "loop_detected": "the same tool call a third time",
    "limit_wall_clock": "90 s wall clock",
    "malformed_tool_call": "a second tool call with input outside the tool's schema",
    "unknown_tool": "a tool the agent was not given",
    "agent_disabled": "a tool answered agent disabled (kill switch)",
    "gateway_error": "a gateway answered neither a valid result nor an expected error",
    "structured_output": "no report_triage answer within the attempts",
    "model_error": "the model call failed",
    "cancelled": "the run was cancelled from outside",
    "schema": "the answer breaks schema 2",
    "evidence_id": "the answer cites an evidence ID no tool returned",
    "policy": "the action class is not allowed for the root cause",
    "low_confidence": "confidence below 0.6",
}
ANSWER_REASONS = ("schema", "evidence_id", "policy", "low_confidence")  # the second group
# Strands' stop reasons that mean a limit was reached, and the reason code each one becomes.
STOP_REASONS = {
    "limit_turns": "limit_turns",
    "limit_total_tokens": "limit_total_tokens",
    "limit_structured_output_attempts": "structured_output",
    "cancelled": "cancelled",
}
EVIDENCE_ID = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class Limits:
    turns: int = 6
    total_tokens: int = 40_000
    structured_output_attempts: int = 2
    tool_calls: int = 8
    loop_repeat: int = 3
    malformed_repairs: int = 1
    wall_clock_s: float = 90.0

    def strands(self) -> dict:
        """The limits argument of an Agent call."""
        return {
            "turns": self.turns,
            "total_tokens": self.total_tokens,
            "structured_output_attempts": self.structured_output_attempts,
        }


def canonical(value: object) -> str:
    """Canonical JSON of a tool input: sorted keys, no spaces, so equal inputs compare equal."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def input_problems(tool_spec: dict, tool_input: object) -> list[str]:
    """Problems of a tool input against the tool's JSON input schema, sorted. Empty means valid.

    Each problem names the path and the failed rule (for example "profile: enum"), never the value,
    because the message goes back to the model and may end up in a record."""
    import jsonschema  # not at module level, as in rl_common.schema

    input_schema = tool_spec.get("inputSchema", {}).get("json", {})
    validator = jsonschema.Draft202012Validator(input_schema)
    found = {("/".join(str(p) for p in e.absolute_path) or "(top)", e.validator) for e in validator.iter_errors(tool_input)}
    return [f"{where}: {rule}" for where, rule in sorted(found)]


def _bodies(tool_result: dict) -> list[object]:
    """The JSON bodies in a tool result: json blocks as they are, text blocks if they parse."""
    bodies = []
    for block in tool_result.get("content", []):
        if "json" in block:
            bodies.append(block["json"])
        elif "text" in block:
            try:
                bodies.append(json.loads(block["text"]))
            except ValueError:
                pass
    return bodies


class Guard:
    """Hook provider for one run. Create one per run; it is not reusable."""

    def __init__(self, limits: Limits, output_tool: str, clock: Callable[[], float] = time.monotonic):
        self.limits = limits
        self.output_tool = output_tool
        self.clock = clock
        self.started = clock()
        self.tool_calls = 0
        self.malformed_tool_calls = 0
        self.returned_ids: list[str] = []
        self.reason: str | None = None
        self.detail = ""
        self._seen: Counter[tuple[str, str]] = Counter()
        self._lock = threading.Lock()

    def register_hooks(self, registry, **kwargs) -> None:
        from strands.hooks import AfterToolCallEvent, BeforeModelCallEvent, BeforeToolCallEvent

        registry.add_callback(BeforeModelCallEvent, self._before_model)
        registry.add_callback(BeforeToolCallEvent, self._before_tool)
        registry.add_callback(AfterToolCallEvent, self._after_tool)

    def stop(self, agent, reason: str, detail: str = "") -> None:
        """End the run with this reason. The first reason wins; safe from another thread."""
        if reason not in REASONS:
            raise ValueError(f"unknown reason: {reason!r}")
        with self._lock:
            if self.reason is None:
                self.reason, self.detail = reason, detail
        agent.cancel()

    def _out_of_time(self) -> bool:
        return self.clock() - self.started >= self.limits.wall_clock_s

    def _before_model(self, event) -> None:
        if self.reason is None and self._out_of_time():
            self.stop(event.agent, "limit_wall_clock")

    def _before_tool(self, event) -> None:
        name = event.tool_use.get("name", "")
        refusal = self._check_tool(event, name)
        if refusal is not None:
            event.cancel_tool = refusal

    def _check_tool(self, event, name: str) -> str | None:
        """None lets the call run; a text refuses it and becomes the tool result the model sees."""
        if self.reason is not None:
            return "The run has stopped."
        if self._out_of_time():
            self.stop(event.agent, "limit_wall_clock")
            return "The run has stopped."
        if name == self.output_tool:
            return None  # Strands checks it against the output model; agent.answer checks it again
        if event.selected_tool is None:
            self.stop(event.agent, "unknown_tool", f"tool name of {len(name)} characters")
            return "The run has stopped."
        if self.tool_calls >= self.limits.tool_calls:
            self.stop(event.agent, "limit_tool_calls")
            return "The run has stopped."
        self.tool_calls += 1
        problems = input_problems(event.selected_tool.tool_spec, event.tool_use.get("input"))
        if problems:
            self.malformed_tool_calls += 1
            if self.malformed_tool_calls > self.limits.malformed_repairs:
                self.stop(event.agent, "malformed_tool_call", problems[0])
                return "The run has stopped."
            return f"The input of {name} does not match its schema ({'; '.join(problems[:3])}). Call it again with valid input."
        key = (name, canonical(event.tool_use.get("input")))
        self._seen[key] += 1
        if self._seen[key] >= self.limits.loop_repeat:
            self.stop(event.agent, "loop_detected", f"{name}, call {self._seen[key]}")
            return "The run has stopped."
        return None

    def _after_tool(self, event) -> None:
        if event.tool_use.get("name") == self.output_tool:
            if self.reason is None and event.result.get("status") == "error":
                self.malformed_tool_calls += 1
            return
        for body in _bodies(event.result):
            if not isinstance(body, dict):
                continue
            if errors.is_error(body) and body["error"] == "agent disabled":
                self.stop(event.agent, "agent_disabled")
            elif isinstance(body.get("evidence_id"), str) and EVIDENCE_ID.fullmatch(body["evidence_id"]):
                self.returned_ids.append(body["evidence_id"])

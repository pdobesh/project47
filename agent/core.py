"""One triage run with Strands (decision A3): the core that the local run and the Runtime share.

    run = run_through(gateway, target, model, system_prompt)
    triage = run_triage(alert, tools, model, system_prompt)

The entry points (agent/local.py and agent/runtime_app.py) build the arguments of run_through(): the
gateway, the target (its alert, and the `source` the code sets), the model from agent.model and the
system prompt from its file. This module knows no profile, no gateway URL and no case. The model sees
the alert name and nothing else about the run: never a case ID, which could give the answer away.

Every run ends with a schema 2 answer or with escalate and a reason code (agent.limits.REASONS).
Nothing here keeps evidence text, a prompt or a model answer outside the returned Triage, and the
Triage holds the model's answer only as raw_proposal and proposal, for the record (decision A7). The
model's responses go to the `recorder` of the caller and nowhere else: they are not part of the
Triage, which agent.telemetry reads.
"""

from __future__ import annotations

import copy
import re
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field

from agent import answer, output
from agent.limits import Guard, Limits
from rl_common import schema

TASK = "Alert: {alert}\nTriage this alert. Read the evidence you need with the tools, then call report_triage once."


@dataclass
class Triage:
    outcome: answer.Outcome
    reason: str | None  # None, or a key of agent.limits.REASONS
    stop_reason: str  # Strands' stop reason, or "error" when the call raised
    turns: int = 0
    tool_calls: int = 0
    malformed_tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    evidence_ids: list[str] = field(default_factory=list)  # every ID a tool returned, in order

    @property
    def escalated(self) -> bool:
        return self.outcome.final["action_class"] == "escalate"

    def as_dict(self) -> dict:
        data = asdict(self)
        data["outcome"] = self.outcome.as_dict()
        return data


def run_triage(
    alert: str,
    tools: Sequence[object] | Callable[[Guard], Sequence[object]],
    model,
    system_prompt: str,
    limits: Limits = Limits(),
    *,
    recorder: Callable[[dict], None] | None = None,
    clock: Callable[[], float] = time.monotonic,
    timer: Callable[..., threading.Timer] = threading.Timer,
) -> Triage:
    """Run one triage. Raises ValueError only for the caller's bugs: a malformed alert name, or a tool
    without a required input field (see check_tools). `recorder` gets every response of the model, in
    order (see ResponseHook)."""
    if not isinstance(alert, str) or not re.match(schema.ALERT_PATTERN, alert):
        raise ValueError("alert does not match the alert pattern of schema 2")
    guard = Guard(limits, output.OUTPUT_TOOL, clock)
    if callable(tools):  # tools that must end the run themselves (agent.strands_tools) need the guard
        tools = tools(guard)
    check_tools(tools)

    from strands import Agent
    from strands.agent.conversation_manager import NullConversationManager

    agent = Agent(
        model=model,
        tools=list(tools),
        system_prompt=system_prompt,
        hooks=[guard] if recorder is None else [guard, ResponseHook(recorder)],
        callback_handler=None,
        conversation_manager=NullConversationManager(),
    )
    # A model call that hangs reaches no hook; the client's read timeout ends it, this ends the run.
    deadline = timer(limits.wall_clock_s, guard.stop, args=(agent, "limit_wall_clock"))
    deadline.daemon = True
    deadline.start()
    try:
        result = agent(TASK.format(alert=alert), structured_output_model=output.report_triage, limits=limits.strands())
    except Exception as error:  # noqa: BLE001 - every failure must end as escalate, see below
        # Only the exception's type is kept: its message may quote the prompt or the evidence.
        outcome = answer.escalate(guard.reason or "model_error", guard.detail or type(error).__name__)
        return _triage(outcome, guard, "error", None)
    finally:
        deadline.cancel()

    outcome = output.decide(
        stop_reason=result.stop_reason,
        structured=result.structured_output,
        guard_reason=guard.reason,
        guard_detail=guard.detail,
        returned_ids=guard.returned_ids,
        alert=alert,
    )
    return _triage(outcome, guard, result.stop_reason, result.invocation_context)


def run_through(gateway, target, model, system_prompt: str, submit: bool = False) -> dict:
    """One run with the tools of a gateway, the same for both entry points. `gateway` is a context manager
    that gives the backend of agent.tools.ToolRunner; `target` has the alert and the `source`.

    Returns the parts of the record: alert, triage, tool_calls and responses. Every failure ends as an
    escalate answer. A connection that fails is `gateway_error` with the exception's type only.

    With `submit`, the checked proposal is sent to the approval workflow over the same connection
    (agent.submit) and `submission` says what became of it."""
    from agent import strands_tools, tools  # not at module level: strands_tools loads Strands
    from agent import submit as approval

    calls: list[dict] = []
    responses: list[dict] = []
    submission: dict | None = None
    try:
        with gateway as backend:
            runner = tools.ToolRunner(target, backend)
            calls = runner.calls
            result = run_triage(
                target.alert,
                lambda guard: strands_tools.build(runner, lambda agent, detail: guard.stop(agent, "gateway_error", detail)),
                model,
                system_prompt,
                recorder=responses.append,
            )
            if submit:
                submission = approval.send(backend, result.as_dict()["outcome"])
        triage = result.as_dict()
    except Exception as error:  # noqa: BLE001 - the connection to the gateway failed: no run, still an escalate
        triage = {"outcome": answer.escalate("gateway_error", type(error).__name__).as_dict()}
    run = {"alert": target.alert, "triage": triage, "tool_calls": calls, "responses": responses}
    if submission is not None:  # kept even if closing the connection failed afterwards
        run["submission"] = submission
    return run


class ResponseHook:
    """Hook provider that hands a copy of every model response to `recorder`, shaped like a Converse response.

    Strands gives the message as the model sent it, with two differences: a tool input that is not JSON
    is {}, and the stop reason end_turn becomes tool_use when the message has a tool call. The token
    counts are named input, output and total (see agent.record). A model call that raised, or that a
    limit cancelled, has no response: Strands then writes a message of its own, which is left out.

    Nothing is cut here. The limits bound the size (6 turns of at most 2 000 output tokens), and a text
    cut before it is redacted could keep half a secret that the redaction no longer knows."""

    def __init__(self, recorder: Callable[[dict], None]):
        self.recorder = recorder

    def register_hooks(self, registry, **kwargs) -> None:
        from strands.hooks import AfterModelCallEvent

        registry.add_callback(AfterModelCallEvent, self._after_model)

    def _after_model(self, event) -> None:
        response = event.stop_response
        if response is None or response.stop_reason == "cancelled":
            return
        message, metadata = response.message, response.message.get("metadata", {})
        usage = metadata.get("usage", {})
        self.recorder({
            "output": {"message": {"role": message["role"], "content": copy.deepcopy(message["content"])}},
            "stopReason": response.stop_reason,
            "usage": {name: usage.get(f"{name}Tokens", 0) for name in ("input", "output", "total")},
            "metrics": {"latencyMs": metadata.get("metrics", {}).get("latencyMs", 0)},
        })


def check_tools(tools: Sequence[object]) -> None:
    """Every tool needs at least one required input field. Strands turns tool input that is not JSON
    into {}; only a required field lets the guard see that as malformed instead of running the tool
    with no input."""
    for item in tools:
        spec = getattr(item, "tool_spec", None) or {}
        if not spec.get("inputSchema", {}).get("json", {}).get("required"):
            name = spec.get("name", type(item).__name__)
            raise ValueError(f"tool {name} has no required input field, so malformed input would pass as {{}}")


def _triage(outcome: answer.Outcome, guard: Guard, stop_reason: str, context) -> Triage:
    usage = dict(context.usage) if context is not None else {}
    return Triage(
        outcome=outcome,
        reason=outcome.violation,
        stop_reason=stop_reason,
        turns=usage.get("turns_taken", 0),
        tool_calls=guard.tool_calls,
        malformed_tool_calls=guard.malformed_tool_calls,
        input_tokens=usage.get("inputTokens", 0),
        output_tokens=usage.get("outputTokens", 0),
        total_tokens=usage.get("totalTokens", 0),
        evidence_ids=list(guard.returned_ids),
    )

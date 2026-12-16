"""A scripted Strands model and fake evidence tools for the core tests (PLAN.md, Session A, step A5).

No AWS and no network. ScriptedModel answers each model call with the next Turn of its script (or
with what a function returns for the call number) and counts the calls. A call after the script has
ended is a test failure: `overrun` is set and the call raises, so a test can assert that no model
call followed a limit.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from strands import tool
from strands.models import Model

from rl_common import errors
from rl_common.evidence import prepare


@dataclass
class Turn:
    calls: list[tuple[str, object]] = field(default_factory=list)  # (tool name, input dict or raw JSON text)
    text: str = ""
    input_tokens: int = 100
    output_tokens: int = 20
    seconds: float = 0.0  # how far the fake clock moves during this call


def call(name: str, tool_input: object, **kwargs) -> Turn:
    return Turn(calls=[(name, tool_input)], **kwargs)


def calls(*pairs: tuple[str, object], **kwargs) -> Turn:
    return Turn(calls=list(pairs), **kwargs)


def report(**fields) -> Turn:
    """The model's final answer: a call of the output tool report_triage."""
    return Turn(calls=[("report_triage", fields)])


def text(words: str, **kwargs) -> Turn:
    return Turn(text=words, **kwargs)


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class ScriptedModel(Model):
    def __init__(self, script: Iterable[Turn] | Callable[[int], Turn], clock: FakeClock | None = None):
        self._script = script if callable(script) else list(script)
        self.clock = clock
        self.calls = 0
        self.overrun = False
        self.config = {"model_id": "scripted"}

    def update_config(self, **model_config) -> None:
        self.config.update(model_config)

    def get_config(self) -> dict:
        return self.config

    async def structured_output(self, output_model, prompt, system_prompt=None, **kwargs):
        raise NotImplementedError("the core uses structured_output_model, not Model.structured_output")
        yield  # pragma: no cover

    def _next(self) -> Turn:
        index = self.calls
        self.calls += 1
        if callable(self._script):
            return self._script(index)
        if index >= len(self._script):
            self.overrun = True
            raise AssertionError(f"model call {index + 1} after the script ended")
        return self._script[index]

    async def stream(self, messages, tool_specs=None, system_prompt=None, **kwargs):
        turn = self._next()
        if self.clock is not None:
            self.clock.now += turn.seconds
        yield {"messageStart": {"role": "assistant"}}
        if turn.text:
            yield {"contentBlockDelta": {"delta": {"text": turn.text}}}
            yield {"contentBlockStop": {}}
        for number, (name, tool_input) in enumerate(turn.calls):
            raw = tool_input if isinstance(tool_input, str) else json.dumps(tool_input)
            yield {"contentBlockStart": {"start": {"toolUse": {"toolUseId": f"call-{self.calls}-{number}", "name": name}}}}
            yield {"contentBlockDelta": {"delta": {"toolUse": {"input": raw}}}}
            yield {"contentBlockStop": {}}
        yield {"messageStop": {"stopReason": "tool_use" if turn.calls else "end_turn"}}
        usage = {"inputTokens": turn.input_tokens, "outputTokens": turn.output_tokens}
        usage["totalTokens"] = turn.input_tokens + turn.output_tokens
        yield {"metadata": {"usage": usage, "metrics": {"latencyMs": 1}}}


def evidence_text(name: str) -> str:
    return f"evidence {name}: kubelet reports disk pressure on /var"


def evidence_id(name: str) -> str:
    return prepare(evidence_text(name)).evidence_id


class Tools:
    """Fake read-only evidence tools that count their calls. Each answers like a gateway tool: a JSON
    text with the evidence result, or an expected error body."""

    def __init__(self, disabled: bool = False):
        self.executed: list[str] = []
        self.disabled = disabled

        @tool
        def read_evidence(name: str) -> str:
            """Read one evidence file by name.

            Args:
                name: The evidence file to read.
            """
            self.executed.append(name)
            if self.disabled:
                return json.dumps(errors.error_body("agent disabled"))
            return json.dumps(prepare(evidence_text(name)).result())

        self.read_evidence = read_evidence

    def all(self) -> list:
        return [self.read_evidence]

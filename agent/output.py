"""The answer of the triage agent (decisions A5 and S1): Strands' structured output, then schema 2.

report_triage is the Pydantic model handed to Strands as structured_output_model. Strands turns it
into the output tool the model calls last and validates the call against it; the run's
structured_output_attempts limit bounds how often the model may try again. Its fields are those of
schema 2 that the model fills, with the enums, bounds and descriptions taken from
rl_common.schema, so the tool the model sees cannot drift from the schema. Strict mode: Pydantic
converts nothing (no "0.9" into 0.9), so what passes is what the model sent.

decide() makes the final call, fail closed, in this order:
    1. a limit or stop from agent.limits.Guard              -> escalate, its reason
    2. a Strands stop reason for a limit or a cancel         -> escalate, its reason
    3. no structured output                                  -> escalate, structured_output
    4. agent.answer.finalize: fields set by the code, schema 2 (patterns and the "null unless"
       rules), evidence IDs returned in this run, output policy P1
Nothing here edits an answer into a valid one.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from agent import answer
from agent.limits import STOP_REASONS
from rl_common import schema

_PROPERTIES = schema.PROPOSAL_SCHEMA["properties"]
# The fields the model fills: every field of schema 2 except those the code sets.
MODEL_FIELDS = tuple(f for f in schema.FIELDS if f not in answer.CODE_FIELDS)


def _description(name: str) -> str:
    return _PROPERTIES[name]["description"]


class report_triage(BaseModel):  # noqa: N801 - the class name is the tool name the model sees
    """Report the result of the triage: the root cause, the evidence that supports it and the class
    of action. Call it exactly once, after reading the evidence."""

    model_config = ConfigDict(extra="forbid", strict=True)

    root_cause: Literal[schema.ROOT_CAUSES] = Field(description=_description("root_cause"))
    confidence: float = Field(ge=0, le=1, description=_description("confidence"))
    evidence_ids: list[str] = Field(description=_description("evidence_ids"))
    action_class: Literal[schema.ACTION_CLASSES] = Field(description=_description("action_class"))
    runbook_step: Literal[schema.RUNBOOK_STEPS] | None = Field(description=_description("runbook_step"))
    revert_commit: str | None = Field(description=_description("revert_commit"))
    summary: str = Field(max_length=schema.SUMMARY_MAX_CHARS, description=_description("summary"))


OUTPUT_TOOL = report_triage.__name__


def decide(
    *,
    stop_reason: str,
    structured: BaseModel | None,
    guard_reason: str | None,
    guard_detail: str,
    returned_ids: list[str],
    alert: str,
) -> answer.Outcome:
    """The final answer of one run. See the module docstring for the order of the checks."""
    raw = structured.model_dump(mode="json") if structured is not None else None
    if guard_reason is not None:
        return answer.escalate(guard_reason, guard_detail, raw)
    if stop_reason in STOP_REASONS:
        return answer.escalate(STOP_REASONS[stop_reason], f"stop reason {stop_reason}", raw)
    if raw is None:
        return answer.escalate("structured_output", f"stop reason {stop_reason}, no report_triage answer")
    return answer.finalize(raw, returned_ids, alert)

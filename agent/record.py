"""The record of one run on disk (decision A7): results/agent/<run id>/

    evidence.json   the evidence IDs the tools returned and every tool call as sent (no texts)
    proposal.json   the outcome: final answer, violation, detail, raw and checked proposal
    meta.json       release, prompt hash, model, counters, stop reason
    responses/turn<k>.json   the k-th response of the model (agent.core.ResponseHook), one file each

responses/ is there only if the run has responses: not for a run without a model call, and not for one of
a release before this file existed. FILES are the ones every run has.

The record comes back in the response of the Runtime (agent.runtime_app); tools/triage.py calls
write(). Every string goes through agent.mcp_client.mask first (account IDs, gateway suffixes, request
IDs, then rl_common.redact): CLAUDE.md allows no unredacted record in Git. The evidence texts are not
copied: the live tool stored each one as live/<sha256>.txt in the evidence bucket, and the ID is the
hash. A response of the model may quote a line of one, already redacted by the tool.

Token counters are named `usage`: a key with "token" in it and a value after it reads as a credential
to the redaction rules, and a saved file must equal its own masked form (see agent.local.run_log).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from agent import mcp_client
from rl_common.redact import redact_text

RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
FILES = ("evidence.json", "proposal.json", "meta.json")


def _names_a_secret(key: object) -> bool:
    """Does redaction take `key=value` for a credential? Alone, neither the key nor the value shows it."""
    return isinstance(key, str) and redact_text(f"{key}=x") != f"{key}=x"


def masked(value: object) -> object:
    if isinstance(value, str):
        return mcp_client.mask(value)
    if isinstance(value, dict):
        return {
            mcp_client.mask(key) if isinstance(key, str) else key:
            "[REDACTED:credential]" if isinstance(item, (str, list, dict)) and _names_a_secret(key) else masked(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [masked(item) for item in value]
    return value


def parts(response: dict) -> dict[str, dict]:
    """The files of a triage response of runtime_app, unmasked."""
    triage = response["triage"]
    outcome = triage["outcome"]
    return {
        "evidence.json": {"alert": response.get("alert"), "evidence_ids": triage.get("evidence_ids", []), "tool_calls": response.get("tool_calls", [])},
        "proposal.json": outcome,
        "meta.json": {
            "mode": response.get("mode"),
            "release": response.get("release"),
            "prompt_hash": response.get("prompt_hash"),
            "model_id": response.get("model_id"),
            "region": response.get("region"),
            "reason": triage.get("reason") or outcome.get("violation"),
            "stop_reason": triage.get("stop_reason"),
            "turns": triage.get("turns"),
            "tool_calls": triage.get("tool_calls"),
            "malformed_tool_calls": triage.get("malformed_tool_calls"),
            "usage": {"input": triage.get("input_tokens"), "output": triage.get("output_tokens"), "total": triage.get("total_tokens")},
            **({"submission": response["submission"]} if "submission" in response else {}),
        },
        **{f"responses/turn{k}.json": item for k, item in enumerate(response.get("responses") or [], 1)},
    }


def write(response: dict, root: Path, run_id: str) -> Path:
    """Write the masked record under root/<run id>/ and return that folder. A response that is an
    error body, not a run, raises ValueError: there is nothing to record."""
    if not RUN_ID.fullmatch(run_id):
        raise ValueError("run id: letters, digits, '_', '.' and '-', at most 64 characters")
    if "triage" not in response:
        raise ValueError("the response holds no run")
    folder = Path(root) / run_id
    folder.mkdir(parents=True, exist_ok=False)  # a record is never overwritten
    for name, data in parts(response).items():
        text = json.dumps(masked(data), indent=2, ensure_ascii=False, sort_keys=True) + "\n"
        (folder / name).parent.mkdir(exist_ok=True)
        (folder / name).write_text(text, encoding="utf-8", newline="\n")
    return folder

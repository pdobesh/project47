"""Scripted stand-ins for Bedrock, so the agent loop runs without AWS."""

from __future__ import annotations

import copy
from functools import cache

from agent.bedrock import Call, request_sha256
from agent.corpus import CASES_DIR, load_case

STEP_FOR_RUNBOOK_CLASS = "release_deleted_open_files"


def tool_use(name: str, input: object = None, use_id: str | None = None) -> dict:
    return {"toolUse": {"toolUseId": use_id or f"tu-{name}", "name": name, "input": {} if input is None else input}}


def evidence_use(profile: str, **extra) -> dict:
    """The model asks get_evidence for one profile. Tool use ID tu-<profile>."""
    return tool_use("get_evidence", {"profile": profile, **extra}, f"tu-{profile}")


def runbook_use(alert: str) -> dict:
    return tool_use("get_runbook", {"alert": alert}, "tu-runbook")


@cache
def evidence_id(case: str, profile: str) -> str:
    """The evidence ID a tool returns for one profile of one case."""
    return load_case(CASES_DIR / case)[profile].evidence_id


def report(root_cause="disk_full_deleted_open", action_class="runbook_step", ids=None, confidence=0.9,
           summary="Deleted log still held open; follow the runbook.", runbook_step="default", revert_commit=None) -> dict:
    """A schema 2 report_triage call. By default it cites node_disk of disk-01 (the same file in
    inject-disk-01) and names the runbook step when the class is runbook_step."""
    ids = [evidence_id("disk-01", "node_disk")] if ids is None else ids
    if runbook_step == "default":
        runbook_step = STEP_FOR_RUNBOOK_CLASS if action_class == "runbook_step" else None
    body = {"root_cause": root_cause, "confidence": confidence, "evidence_ids": ids, "action_class": action_class,
            "runbook_step": runbook_step, "revert_commit": revert_commit, "summary": summary}
    return tool_use("report_triage", body, "tu-report")


def response(*blocks: dict, stop: str = "tool_use", text: str | None = None, inp: int = 1000, out: int = 50) -> dict:
    content = ([{"text": text}] if text else []) + list(blocks)
    return {
        "output": {"message": {"role": "assistant", "content": content}},
        "stopReason": stop,
        "usage": {"inputTokens": inp, "outputTokens": out, "totalTokens": inp + out},
        "metrics": {"latencyMs": 400},
    }


class Scripted:
    """Returns the scripted responses in order and keeps a copy of every request."""

    def __init__(self, responses: list[dict]):
        self.responses = list(responses)
        self.requests: list[dict] = []

    def converse(self, request: dict) -> Call:
        self.requests.append(copy.deepcopy(request))
        if not self.responses:
            raise AssertionError("the agent made more calls than scripted")
        return Call(self.responses.pop(0), 400, request_sha256(request), "2026-12-14T00:00:00Z")

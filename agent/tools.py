"""The tools of the local loop: five read-only evidence tools and report_triage.

Every evidence tool takes no input and returns the success body of decision S4 as JSON text,
{"text", "evidence_id", "truncated"}, for the current case (agent.corpus: redacted, cut, hashed).
Nothing else is reachable: no commands, no files, no network, no write. A request for any other tool
name ends the run as escalate (agent.local). Phase A7 replaces the five tools with `get_evidence`
and `get_runbook` behind the cases gateway; the result body stays the same.

`EvidenceTools.returned` maps each tool that was run to the evidence ID it returned, which is what
the evidence ID check (decision S2) compares the answer against.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

from agent import answer
from agent.corpus import load_case
from rl_common import schema
from rl_common.evidence import PROFILES

REPORT = "report_triage"

DESCRIPTIONS = {
    "node_disk": "Disk usage of the node: df, inode use, du of /var/lib, and files that are deleted but still held open (lsof +L1).",
    "node_kernel": "Kernel log of the node for the last three hours (journalctl -k), including OOM killer messages.",
    "k8s_workload": "Pods on the node in the affected namespace, node conditions, one pod in detail, and recent events.",
    "k8s_release": "Deployments, ReplicaSets, Flux kustomization status, recent commits to the GitOps repository and the latest diff.",
    "backup_status": "The database backup CronJob, its recent jobs, the newest backup objects in S3 and the log of the latest job.",
}
REPORT_DESCRIPTION = "Report the final triage answer. Call it exactly once, as the last step."


class UnknownTool(Exception):
    pass


def report_input_schema() -> dict:
    """Schema 2 without the fields the code sets. Nova accepts only type, properties and required at
    the top level of a tool input schema (Brief 5 decision M2), so the conditional rules of
    rl_common.schema stay on our side and run in answer.finalize()."""
    full = schema.PROPOSAL_SCHEMA
    properties = {k: copy.deepcopy(v) for k, v in full["properties"].items() if k not in answer.CODE_FIELDS}
    required = [k for k in full["required"] if k not in answer.CODE_FIELDS]
    return {"type": "object", "properties": properties, "required": required}


def report_spec() -> dict:
    return {"toolSpec": {"name": REPORT, "description": REPORT_DESCRIPTION, "inputSchema": {"json": report_input_schema()}}}


def evidence_specs() -> list[dict]:
    empty = {"type": "object", "properties": {}}
    return [{"toolSpec": {"name": p, "description": DESCRIPTIONS[p], "inputSchema": {"json": empty}}} for p in PROFILES]


class EvidenceTools:
    """Serves the evidence of one case and remembers what was served."""

    def __init__(self, case_dir: Path):
        self._evidence = load_case(case_dir)
        self.returned: dict[str, str] = {}  # tool name -> evidence ID
        self.calls: list[str] = []

    def run(self, name: str) -> str:
        if name not in self._evidence:
            raise UnknownTool(name)
        ev = self._evidence[name]
        self.returned[name] = ev.evidence_id
        self.calls.append(name)
        return json.dumps(ev.result(), ensure_ascii=False)

    def all_sections(self) -> str:
        """All five evidence results at once, for single-shot mode."""
        parts = []
        for name in PROFILES:
            body = json.loads(self.run(name))
            parts.append(
                f'<evidence tool="{name}" evidence_id="{body["evidence_id"]}" truncated="{str(body["truncated"]).lower()}">\n'
                f"{body['text']}\n</evidence>"
            )
        return "\n\n".join(parts)

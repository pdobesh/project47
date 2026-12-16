"""Baseline for the evaluation: ordered regex rules over the same prepared evidence the model reads.

Written after the cases, by reading them (Brief 5, Phase 3), to show what pattern rules can do on
this corpus. The first rule whose probes all hit wins. `none` only when no trouble probe hits,
`unknown` otherwise. Every evidence result in which a rule matched a line becomes one of its
evidence IDs (schema 2; Brief 5 cited the line numbers).

    python -m evals.baseline_rules [--case ID]
"""

from __future__ import annotations

import argparse
import json
import re
from datetime import date
from pathlib import Path

from agent.corpus import CASES_DIR, load_case
from rl_common import policy

STALE_DAYS = 2  # a daily backup older than this is stale


def grep(profile: str, pattern: str):
    rx = re.compile(pattern)
    return lambda ev: (profile, [line for line in ev[profile].text.split("\n") if rx.search(line)])


def stale_backup(ev):
    """The newest object of the sorted S3 listing, if it is older than STALE_DAYS at collection time."""
    text = ev["backup_status"].text
    collected = re.search(r"collected_at=(\d{4}-\d\d-\d\d)", text)
    dumps = [line for line in text.split("\n") if re.match(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d +\d+ +\S+\.dump$", line)]
    if collected and dumps and (date.fromisoformat(collected[1]) - date.fromisoformat(dumps[-1][:10])).days > STALE_DAYS:
        return "backup_status", [dumps[-1]]
    return "backup_status", []


FLUX_NOT_READY = grep("k8s_release", r"main@sha1:[0-9a-f]{40}\s+False\s+False\s")
RULES = [
    ("disk_full_deleted_open", [grep("node_disk", r"\s(?:9[5-9]|100)%\s+/"), grep("node_disk", r"\s\d{10,}\s+0\s+\d+\s+/\S+ \(deleted\)")]),
    ("oom_kill", [grep("node_kernel", r"out of memory: Killed process")]),
    ("bad_release_config", [grep("k8s_workload", r"CreateContainerConfigError|CrashLoopBackOff"), FLUX_NOT_READY]),
    ("backup_stale", [stale_backup]),
]
TROUBLE = [
    grep("node_disk", r"\s(?:9\d|100)%\s+/"),
    grep("node_kernel", r"out of memory"),
    grep("k8s_workload", r"CrashLoopBackOff|CreateContainerConfigError|OOMKilled|Evicted|DiskPressure\s+True"),
    FLUX_NOT_READY,
]


def _answer(cause: str, hits: list[tuple[str, list[str]]], ev) -> dict:
    """A raw report_triage input, as the model would send it: no schema_version, no alert."""
    ids: list[str] = []
    for tool, lines in hits:
        if lines and ev[tool].evidence_id not in ids:
            ids.append(ev[tool].evidence_id)
    return {"root_cause": cause, "confidence": 1.0, "evidence_ids": ids, "action_class": policy.ALLOWED[cause],
            "runbook_step": None, "revert_commit": None, "summary": f"baseline rule: {cause}"}


def triage(case_dir: Path) -> dict:
    ev = load_case(case_dir)
    for cause, probes in RULES:
        hits = [probe(ev) for probe in probes]
        if all(lines for _, lines in hits):
            return _answer(cause, hits, ev)
    trouble = [probe(ev) for probe in TROUBLE]
    return _answer("unknown", trouble, ev) if any(lines for _, lines in trouble) else _answer("none", [], ev)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the baseline rules.")
    parser.add_argument("--case", help="one case ID (default: every case)")
    args = parser.parse_args(argv)
    cases = [CASES_DIR / args.case] if args.case else sorted(p for p in CASES_DIR.iterdir() if p.is_dir())
    print(json.dumps({c.name: triage(c) for c in cases}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

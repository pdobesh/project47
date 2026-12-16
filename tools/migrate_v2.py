"""Migrate the Brief 5 data to proposal schema 2 (Phase A2, brief step 3). Idempotent.

    python tools/migrate_v2.py           # rewrite what is still schema 1
    python tools/migrate_v2.py --check   # list what is still schema 1; exit 1 if anything is

What it rewrites. Each file gets "schema_version": 2, so a second run finds nothing to do:
- cases/<id>/expected.json: {root_cause, action_class} gains schema_version. The graded fields stay
  as they are; the Brief 5 cases name no runbook step and no commit to grade.
- evals/baseline.json: the count evidence_refs_valid becomes evidence_ids_valid, and from_results
  points at the archived run in results/agent/v1/.
- results/agent/v1/<label>.json, the stored proposals of the archived Brief 5 run: in each
  raw_proposal, proposal becomes summary, evidence_refs becomes evidence_ids, and runbook_step and
  revert_commit are added as null. The count evidence_refs_valid and the violation evidence_ref
  take their schema 2 names. Final answers and violations are not recomputed.

What it leaves alone: the recordings in recordings/v1/. They are what the model said. They cannot be
replayed, because the request hash covers the tools and the tools changed; the first evaluation through
the gateway (after Phase A7) records new ones.

evidence_refs -> evidence_ids, without repairing anything (CLAUDE.md: never repair a model answer).
The recorded tool text is the case evidence. A reference becomes the evidence ID that the schema 2
tool returns for that case and tool only if Brief 5 accepted it: the tool was returned in that run
(read from the recorded tool calls) and every cited line exists in the Brief 5 text of that tool
(Brief 5 numbering, frozen below). A reference that Brief 5 rejected stays as it was, so the
migrated proposal fails schema 2 where the original failed Brief 5. The script checks that its
verdicts give exactly the recorded violations and writes nothing if one differs.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))  # run as a script: python tools/migrate_v2.py

from rl_common.evidence import PROFILES, prepare  # noqa: E402
from rl_common.redact import redact  # noqa: E402

ARCHIVE = "v1"
# Brief 5 evidence.py, frozen: redact, cap each line at 1,000 characters, and above 4,000 characters
# keep 3,000 from the start and 1,000 from the end around one marker line. Only the count matters.
V1_LIMIT, V1_HEAD, V1_TAIL, V1_MAX_LINE = 4000, 3000, 1000, 1000
# Violations after which Brief 5 had checked the references: evidence_ref means one failed.
REFS_CHECKED = {None, "policy", "low_confidence", "evidence_ref"}
RENAMED_COUNT = ("evidence_refs_valid", "evidence_ids_valid")
RENAMED_VIOLATION = ("evidence_ref", "evidence_id")


class MigrationError(Exception):
    """The migration would not reproduce what Brief 5 recorded: nothing is written."""


@dataclass(frozen=True)
class Change:
    path: Path
    text: str
    what: str


def dump(data: dict, ensure_ascii: bool = True) -> str:
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=ensure_ascii) + "\n"


def v1_line_count(raw: str) -> int:
    """How many numbered lines Brief 5 showed for this evidence text."""
    lines = []
    for line in redact(raw)[0].splitlines():
        if len(line) > V1_MAX_LINE:
            line = f"{line[:V1_MAX_LINE]} [... {len(line) - V1_MAX_LINE} characters cut]"
        lines.append(line)
    if sum(len(line) + 1 for line in lines) <= V1_LIMIT:
        return len(lines)
    head = size = 0
    for line in lines:
        if size + len(line) + 1 > V1_HEAD:
            break
        head, size = head + 1, size + len(line) + 1
    tail = size = 0
    for line in reversed(lines[head:]):
        if size + len(line) + 1 > V1_TAIL:
            break
        tail, size = tail + 1, size + len(line) + 1
    return head + 1 + tail


class Corpus:
    """Per case and tool: the schema 2 evidence ID and the Brief 5 line count."""

    def __init__(self, cases_dir: Path):
        self.cases_dir = Path(cases_dir)
        self._cache: dict[str, dict[str, tuple[str, int]]] = {}

    def __getitem__(self, case: str) -> dict[str, tuple[str, int]]:
        if case not in self._cache:
            entry = {}
            for profile in PROFILES:
                raw = (self.cases_dir / case / f"{profile}.txt").read_text(encoding="utf-8")
                entry[profile] = (prepare(raw).evidence_id, v1_line_count(raw))
            self._cache[case] = entry
        return self._cache[case]


def returned_tools(recordings: Path, record: dict) -> set[str]:
    """The tools Brief 5 ran before the report: all five outside tool mode, else read from the
    recorded calls. Every call but the last was answered with tool results; the last one ended the run."""
    if record["mode"] != "tool":
        return set(PROFILES)
    run_dir = Path(recordings) / record["case"] / "tool" / f"run{record['run']}"
    steps = sorted(run_dir.glob("step*.json"), key=lambda p: int(p.stem[4:]))
    if not steps:
        raise MigrationError(f"{run_dir}: no recorded calls")
    names = set()
    for path in steps[:-1]:
        message = json.loads(path.read_text(encoding="utf-8"))["response"].get("output", {}).get("message") or {}
        names.update(b["toolUse"].get("name") for b in message.get("content", []) if "toolUse" in b)
    return names & set(PROFILES)


def _accepted(ref: object, returned: set[str], counts: dict[str, int]) -> bool:
    if not isinstance(ref, dict) or set(ref) != {"tool", "lines"} or ref["tool"] not in returned:
        return False
    lines = ref["lines"]
    return (
        isinstance(lines, list)
        and bool(lines)
        and all(isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= counts[ref["tool"]] for n in lines)
    )


def migrate_proposal(raw: object, corpus: dict[str, tuple[str, int]], returned: set[str]) -> tuple[object, bool | None]:
    """Return (schema 2 raw proposal, whether Brief 5 rejected a reference). None: nothing to judge."""
    if not isinstance(raw, dict) or "evidence_ids" in raw:
        return raw, None
    out = {k: v for k, v in raw.items() if k not in ("evidence_refs", "proposal")}
    if "proposal" in raw:
        out["summary"] = raw["proposal"]
    rejected = None
    if "evidence_refs" in raw:
        refs = raw["evidence_refs"]
        if isinstance(refs, list):
            counts = {tool: count for tool, (_, count) in corpus.items()}
            ids: list[object] = []
            rejected = False
            for ref in refs:
                if _accepted(ref, returned, counts):
                    evidence_id = corpus[ref["tool"]][0]
                    if evidence_id not in ids:
                        ids.append(evidence_id)
                else:
                    ids.append(ref)  # stays as Brief 5 had it, and fails schema 2
                    rejected = True
            out["evidence_ids"] = ids
        else:
            out["evidence_ids"] = refs
    out.setdefault("runbook_step", None)
    out.setdefault("revert_commit", None)
    return out, rejected


def migrate_results(data: dict, cases_dir: Path, recordings: Path) -> dict:
    corpus = Corpus(cases_dir)
    runs = []
    for record in data["runs"]:
        returned = returned_tools(recordings, record) if isinstance(record.get("raw_proposal"), dict) else set()
        raw, rejected = migrate_proposal(record["raw_proposal"], corpus[record["case"]], returned)
        if record["violation"] in REFS_CHECKED and rejected is not None and rejected != (record["violation"] == "evidence_ref"):
            raise MigrationError(
                f"{record['case']} {record['mode']} run{record['run']}: Brief 5 recorded {record['violation']!r}, "
                f"the frozen check says {'rejected' if rejected else 'accepted'}"
            )
        violation = RENAMED_VIOLATION[1] if record["violation"] == RENAMED_VIOLATION[0] else record["violation"]
        runs.append({**record, "raw_proposal": raw, "violation": violation})
    modes = {
        mode: {**summary, "counts": {RENAMED_COUNT[1] if k == RENAMED_COUNT[0] else k: v for k, v in summary["counts"].items()}}
        for mode, summary in data["modes"].items()
    }
    old, new = f" ({RENAMED_VIOLATION[0]})", f" ({RENAMED_VIOLATION[1]})"
    by_case = {
        case: {k: [s.replace(old, new) for s in v] if isinstance(v, list) else v for k, v in entry.items()}
        for case, entry in data["by_case"].items()
    }
    return {**data, "schema_version": 2, "runs": runs, "modes": modes, "by_case": by_case}


def migrate_baseline(data: dict) -> dict:
    source = Path(data["from_results"])
    if source.parent.name != ARCHIVE:
        source = source.parent / ARCHIVE / source.name
    modes = {
        mode: {side: {RENAMED_COUNT[1] if k == RENAMED_COUNT[0] else k: v for k, v in limits.items()} for side, limits in sides.items()}
        for mode, sides in data["modes"].items()
    }
    return {**data, "schema_version": 2, "from_results": source.as_posix(), "modes": modes}


def migrate_expected(data: dict) -> dict:
    return {**data, "schema_version": 2}


def plan(root: Path = REPO) -> list[Change]:
    """Every file that is still schema 1, with its schema 2 text."""
    root = Path(root)
    changes = []
    for path in sorted((root / "cases").glob("*/expected.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("schema_version") != 2:
            changes.append(Change(path, dump(migrate_expected(data)), "expected answer"))
    baseline = root / "evals" / "baseline.json"
    if baseline.exists():
        data = json.loads(baseline.read_text(encoding="utf-8"))
        if data.get("schema_version") != 2:
            changes.append(Change(baseline, dump(migrate_baseline(data)), "baseline"))
    for path in sorted((root / "results" / "agent" / ARCHIVE).glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("schema_version") != 2:
            recordings = root / "recordings" / ARCHIVE / path.stem
            new = migrate_results(data, root / "cases", recordings)
            changes.append(Change(path, dump(new, ensure_ascii=False), f"stored proposals ({len(new['runs'])} runs)"))
    return changes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Migrate the Brief 5 data to proposal schema 2.")
    parser.add_argument("--check", action="store_true", help="list what is still schema 1; exit 1 if anything is")
    parser.add_argument("--root", type=Path, default=REPO, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        changes = plan(args.root)
    except MigrationError as exc:
        print(f"MIGRATION STOPPED, nothing written: {exc}", file=sys.stderr)
        return 2
    for change in changes:
        print(f"{'to migrate' if args.check else 'migrated'}: {change.path.relative_to(args.root).as_posix()} ({change.what})")
    if args.check:
        if not changes:
            print("nothing to migrate: every file is schema 2")
        return 1 if changes else 0
    for change in changes:
        change.path.write_text(change.text, encoding="utf-8", newline="\n")
    print(f"{len(changes)} files migrated" if changes else "nothing to migrate: every file is schema 2")
    return 0


if __name__ == "__main__":
    sys.exit(main())

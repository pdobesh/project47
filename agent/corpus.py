"""Load the evidence of one case and prepare it exactly as a tool returns it.

This is the only code that turns case evidence files into tool results (CLAUDE.md, agent and tool
rules). It reads the five evidence files of a case by name and nothing else from the case directory.
Each text goes through rl_common.evidence.prepare() (redact, cut, evidence ID): the function the
tool Lambda runs from Phase A4 on, so a local run and a run through the gateway return the same
text and the same evidence ID.

Brief 5 numbered the lines here (decision E3 there). Schema 2 cites a whole result by its evidence
ID instead (decision S2), so the text has no line numbers.

    python -m agent.corpus --dump .scratch/prompt-dump     # write what the model would see, per case
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from rl_common.evidence import PROFILES, Evidence, prepare
from rl_common.schema import ALERT_PATTERN

CASES_DIR = Path(__file__).resolve().parents[1] / "cases"
CASE_MAP_FILE = "case_map.yaml"
NUMBER = re.compile(r"c[0-9]{3}")
ALERT = re.compile(ALERT_PATTERN)


class CaseMapError(ValueError):
    """cases/case_map.yaml is not a one-to-one map of numbers to real cases, each with an alert."""


@dataclass(frozen=True)
class CaseEntry:
    """One line of the case map: the number the tools know, the drill directory, the alert."""

    number: str
    case: str
    alert: str

    @property
    def source(self) -> str:
        """The `source` the code writes into every tool call for this case (decision S3)."""
        return f"case:{self.number}"


def load_case(case_dir: Path) -> dict[str, Evidence]:
    """Read the five evidence files of one case, by name, and prepare each."""
    return {profile: prepare((Path(case_dir) / f"{profile}.txt").read_text(encoding="utf-8")) for profile in PROFILES}


def load_case_map(cases_dir: Path = CASES_DIR, path: Path | None = None) -> dict[str, CaseEntry]:
    """Case directory name -> its entry. The one reader of the map (the agent, the evaluation and
    tools/upload_evidence.py). Refuses a map that is not one to one, names a directory that is not a
    case, or gives a case anything but one alert name."""
    import yaml  # only here: the evidence loading above needs no YAML parser

    path = Path(path) if path else Path(cases_dir) / CASE_MAP_FILE
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not raw:
        raise CaseMapError(f"{path.name}: must be a mapping of case numbers to {{case, alert}}")
    by_case: dict[str, CaseEntry] = {}
    for number, entry in raw.items():
        if not isinstance(number, str) or not NUMBER.fullmatch(number):
            raise CaseMapError(f"{path.name}: {number!r} is not a case number like c001")
        if not isinstance(entry, dict) or set(entry) != {"case", "alert"}:
            raise CaseMapError(f"{path.name}: {number} must give exactly a case and an alert")
        case, alert = entry["case"], entry["alert"]
        if not isinstance(case, str) or "/" in case or "\\" in case or case.startswith(".") or not (Path(cases_dir) / case).is_dir():
            raise CaseMapError(f"{path.name}: {number} names {case!r}, which is not a case directory")
        if not isinstance(alert, str) or not ALERT.fullmatch(alert):
            raise CaseMapError(f"{path.name}: {number} has {alert!r}, which is not an alert name")
        if case in by_case:
            raise CaseMapError(f"{path.name}: {case} has two numbers, {by_case[case].number} and {number}")
        by_case[case] = CaseEntry(number, case, alert)
    return by_case


def case_entry(case_dir: Path) -> CaseEntry:
    """The map entry of a case directory, from the map next to it."""
    case_dir = Path(case_dir)
    entry = load_case_map(case_dir.parent).get(case_dir.name)
    if entry is None:
        raise CaseMapError(f"{case_dir.name} has no number in {CASE_MAP_FILE}")
    return entry


def find_case(name: str, cases_dir: Path = CASES_DIR) -> Path:
    """A case directory from its number (c001) or its directory name. CaseMapError if neither."""
    for entry in load_case_map(cases_dir).values():
        if name in (entry.number, entry.case):
            return Path(cases_dir) / entry.case
    raise CaseMapError(f"no case {name!r} in {CASE_MAP_FILE}")


def _dump(target: Path, cases_dir: Path) -> int:
    case_ids = sorted(p.name for p in cases_dir.iterdir() if p.is_dir())
    for case_id in case_ids:
        out = target / case_id
        out.mkdir(parents=True, exist_ok=True)
        for profile, ev in load_case(cases_dir / case_id).items():
            (out / f"{profile}.txt").write_text(ev.text + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {len(case_ids)} cases x {len(PROFILES)} profiles to {target}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dump", type=Path, required=True, help="directory for the prepared texts")
    parser.add_argument("--cases", type=Path, default=CASES_DIR)
    args = parser.parse_args(argv)
    return _dump(args.dump, args.cases)


if __name__ == "__main__":
    sys.exit(main())

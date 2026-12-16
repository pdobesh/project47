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
import sys
from pathlib import Path

from rl_common.evidence import PROFILES, Evidence, prepare

CASES_DIR = Path(__file__).resolve().parents[1] / "cases"


def load_case(case_dir: Path) -> dict[str, Evidence]:
    """Read the five evidence files of one case, by name, and prepare each."""
    return {profile: prepare((Path(case_dir) / f"{profile}.txt").read_text(encoding="utf-8")) for profile in PROFILES}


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

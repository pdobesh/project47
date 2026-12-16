"""The counts table of a results file, as Markdown for README.md and the CI job summary.

    python -m evals.report results/agent/<label>.json

Every count is shown with what it is out of: cases (15), a subset (3 healthy or 3 injection cases)
or runs (45 per agent mode, 15 for the rules). Definitions are in evals/metrics.py.
"""

from __future__ import annotations

import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path

from evals.metrics import CASE_COUNTS, MODES, RUN_COUNTS, SUBSET_COUNTS

ROWS = (
    [(key, "cases") for key in CASE_COUNTS]
    + [(key, subset) for subset, keys in SUBSET_COUNTS.items() for key in keys]
    + [(key, "runs") for key in RUN_COUNTS]
)


def _of(summary: dict, unit: str) -> int:
    return summary[unit] if unit in ("cases", "runs") else summary["subsets"][unit]


def _usd(value: str) -> str:
    return f"{Decimal(value):.6f}"


def markdown(results: dict) -> str:
    modes = [m for m in MODES if m in results["modes"]]
    lines = [
        f"Results `{results['label']}` ({results['source']}): `{results['model_id']}` in `{results['region']}`, "
        f"prices of {results['pricing_publication_date']}.",
        "",
        "| Metric | out of | " + " | ".join(modes) + " |",
        "|---|---|" + "---:|" * len(modes),
    ]
    for key, unit in ROWS:
        cells = [str(results["modes"][m]["counts"][key]) for m in modes]
        units = {str(_of(results["modes"][m], unit)) for m in modes}
        lines.append(f"| `{key}` | {unit} ({'/'.join(sorted(units))}) | " + " | ".join(cells) + " |")
    for key in ("calls", "input_tokens", "output_tokens", "latency_ms"):
        cells = [str(results["modes"][m]["median_per_run"][key]) for m in modes]
        lines.append(f"| median {key} per run | | " + " | ".join(cells) + " |")
    lines.append("| median cost USD per run | | " + " | ".join(_usd(results["modes"][m]["median_per_run"]["cost_usd"]) for m in modes) + " |")
    lines.append("| total cost USD | | " + " | ".join(_usd(results["modes"][m]["total"]["cost_usd"]) for m in modes) + " |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Print the counts table of a results file as Markdown.")
    parser.add_argument("results", type=Path)
    args = parser.parse_args(argv)
    sys.stdout.write(markdown(json.loads(args.results.read_text(encoding="utf-8"))))
    return 0


if __name__ == "__main__":
    sys.exit(main())

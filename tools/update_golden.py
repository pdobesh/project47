"""Write bootstrap/tests/golden/<role>.json from what Terraform renders.

Runs `terraform test -json` in bootstrap/ with the mocked provider (no AWS access). When a role differs
from its golden file, the test's error message carries the rendered roles as JSON after "Rendered: ".
This script takes them from there and writes one pretty-printed file per role, keys sorted, so that
`git diff` shows the full policy change for review. Resource policies (bootstrap/observability.tf)
come after "Rendered resource policies: " and go to tests/golden/resource-policies/<name>.json.
Policy parts that no role carries yet come after "Rendered policy parts: " and go to
tests/golden/parts/<name>.json, and managed policies after "Rendered managed policies: " to
tests/golden/managed/<name>.json.

Usage (from the repository root):
    python tools/update_golden.py            # write the files that differ
    python tools/update_golden.py --check    # exit 1 if any file would change (no writes)

Review the diff before committing: a golden file is the reviewed statement of what a role may do.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MARKER = "Rendered: "
# Marker -> the subdirectory of tests/golden/ its documents go to.
MARKERS = {MARKER: "", "Rendered resource policies: ": "resource-policies", "Rendered policy parts: ": "parts",
           "Rendered managed policies: ": "managed"}
# The rendered JSON comes from test output, which a pull request controls: a role name is used as a
# file name only if it looks like one of ours.
ROLE_NAME = re.compile(r"rl-[a-z0-9-]{1,60}")


def find_tool(name: str) -> str:
    """An executable from PATH only: never from the current directory, never from inside this repository."""
    os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"  # Windows: do not search the current directory first
    found = shutil.which(name)
    if found is None:
        raise FileNotFoundError(f"{name} is not on PATH")
    resolved = Path(found).resolve()
    if resolved.is_relative_to(ROOT):
        raise PermissionError(f"refusing {resolved}: an executable inside the repository")
    return str(resolved)


def golden_path(golden_dir: Path, name: str) -> Path:
    """Where the golden file of `name` goes; refuses anything that is not a plain role name."""
    if not ROLE_NAME.fullmatch(name):
        raise ValueError(f"refusing role name {name!r}: expected rl-<lowercase letters, digits, hyphens>")
    path = (golden_dir / f"{name}.json").resolve()
    if path.parent != golden_dir.resolve():
        raise ValueError(f"refusing role name {name!r}: it leaves {golden_dir}")
    return path


def rendered_roles(test_output_lines: list[str], marker: str = MARKER) -> dict[str, dict]:
    """Collect the rendered documents after `marker` from `terraform test -json` output lines."""
    roles: dict[str, dict] = {}
    decoder = json.JSONDecoder()
    for line in test_output_lines:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") != "diagnostic":
            continue
        detail = (event.get("diagnostic") or {}).get("detail") or ""
        start = detail.find(marker)
        if start < 0:
            continue
        value, _ = decoder.raw_decode(detail[start + len(marker):])
        roles.update(value)
    return roles


def golden_text(document: dict) -> str:
    return json.dumps(document, indent=2, sort_keys=True) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--module", default="bootstrap", help="root module directory (default: bootstrap)")
    parser.add_argument("--check", action="store_true", help="only report, write nothing")
    args = parser.parse_args()

    module = ROOT / args.module
    golden_dir = module / "tests" / "golden"
    try:
        terraform = find_tool("terraform")
    except (FileNotFoundError, PermissionError) as exc:
        print(exc, file=sys.stderr)
        return 2

    result = subprocess.run(
        [terraform, "test", "-json", "-no-color"],
        cwd=module, capture_output=True, text=True, encoding="utf-8", check=False,
    )
    lines = result.stdout.splitlines()
    rendered = {sub: rendered_roles(lines, marker) for marker, sub in MARKERS.items()}
    if not any(rendered.values()):
        if result.returncode == 0:
            print("All golden files match.")
            return 0
        # Another assertion failed, for example a golden file whose role was removed.
        print("terraform test failed, but no role differs from its golden file:", file=sys.stderr)
        for line in result.stdout.splitlines():
            if '"type":"diagnostic"' in line.replace(" ", ""):
                print("  " + json.loads(line)["@message"], file=sys.stderr)
        return 1

    try:
        paths = {
            (sub, name): golden_path(golden_dir / sub if sub else golden_dir, name)
            for sub, documents in rendered.items() for name in documents
        }
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    for (sub, name), path in sorted(paths.items()):
        print(f"{'differs' if args.check else 'writing'}: {path.relative_to(ROOT.resolve()).as_posix()}")
        if not args.check:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(golden_text(rendered[sub][name]), encoding="utf-8", newline="\n")

    return 1 if args.check else 0


if __name__ == "__main__":
    sys.exit(main())

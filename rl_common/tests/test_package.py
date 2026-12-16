"""rl_common goes into the Lambda zip, which holds no third-party package (decision T5)."""

import ast
import subprocess
import sys
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent.parent
MODULES = sorted(p for p in PACKAGE.glob("*.py"))


def top_level_imports(path: Path) -> set[str]:
    names = set()
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.add((node.module or "").split(".")[0])
    return names


def test_modules_import_only_the_standard_library_at_module_level():
    allowed = set(sys.stdlib_module_names) | {"__future__", "rl_common"}
    for path in MODULES:
        extra = top_level_imports(path) - allowed
        assert not extra, f"{path.name} imports {sorted(extra)} at module level"


def test_every_module_imports_without_third_party_packages():
    names = ", ".join(f"rl_common.{p.stem}" for p in MODULES if p.stem != "__init__")
    code = (
        "import sys\n"
        f"sys.path.insert(0, {str(PACKAGE.parent)!r})\n"
        "for blocked in ('jsonschema', 'yaml', 'boto3', 'botocore'):\n"
        "    sys.modules[blocked] = None\n"
        f"import {names}\n"
    )
    done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr

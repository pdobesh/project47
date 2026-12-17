"""Build the zip of a tool function (decision T5).

    python tools/package_lambda.py cases                    # writes build/lambda/rl-tool-cases.zip
    python tools/package_lambda.py live                     # writes build/lambda/rl-tool-live.zip
    python tools/package_lambda.py cases --out other.zip

The zip keeps the repository layout, so the handler finds its files the same way in a test and in
Lambda (handler gateway.functions.<function>.handler.lambda_handler). It holds:
  gateway/__init__.py  gateway/functions/__init__.py
  gateway/functions/common.py  gateway/functions/tool_input.py
  gateway/functions/<function>/__init__.py  gateway/functions/<function>/handler.py
  gateway/tools.schema.json
  gateway/runbook_map.json      built now by tools/build_runbook_map.py from the sample rules
  rl_common/*.py                without the tests
and nothing else: no third-party package (boto3 comes with the runtime), no tests, no cache files.
Before it writes, it checks that every module imports only the standard library, gateway and
rl_common at module level, and that no file has a CR line end.

The build is reproducible: entries in sorted order, each with the timestamp 1980-01-01 00:00, mode
0644 and deflate level 9. It prints the zip's SHA-256 in base64, which is what Terraform's
filebase64sha256() gives for the function's source_code_hash (Phase A5).
"""

from __future__ import annotations

import argparse
import ast
import base64
import hashlib
import io
import sys
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TOOLS = Path(__file__).resolve().parent
for folder in (REPO, TOOLS):  # run as a script, or loaded by path from a test
    if str(folder) not in sys.path:
        sys.path.append(str(folder))

import build_runbook_map  # noqa: E402

FUNCTIONS = {"cases": "rl-tool-cases", "live": "rl-tool-live"}  # function folder -> Lambda function name
OUT_DIR = REPO / "build" / "lambda"
RUNBOOK_MAP = "gateway/runbook_map.json"
DATE_TIME = (1980, 1, 1, 0, 0, 0)
MODE = 0o100644  # a regular file, rw-r--r--
OWN_PACKAGES = {"gateway", "rl_common"}
# rl_common modules only the agent uses: the Lambda zips stay as deployed (their hash is in the Brief 6 state).
AGENT_ONLY = {"texthash.py"}


class PackageError(Exception):
    pass


def sources(function: str) -> list[str]:
    """The repository files that go into the zip of one function, as sorted relative paths."""
    if function not in FUNCTIONS:
        raise PackageError(f"unknown function {function!r}; known: {', '.join(sorted(FUNCTIONS))}")
    names = [
        "gateway/__init__.py",
        "gateway/functions/__init__.py",
        "gateway/functions/common.py",
        "gateway/functions/tool_input.py",
        f"gateway/functions/{function}/__init__.py",
        f"gateway/functions/{function}/handler.py",
        "gateway/tools.schema.json",
    ]
    names += [p.relative_to(REPO).as_posix() for p in (REPO / "rl_common").glob("*.py") if p.name not in AGENT_ONLY]
    return sorted(names)


def check_module(name: str, data: bytes) -> None:
    """Refuse a module that imports a third-party package at module level (decision T5)."""
    allowed = set(sys.stdlib_module_names) | {"__future__"} | OWN_PACKAGES
    for node in ast.parse(data.decode("utf-8"), filename=name).body:
        if isinstance(node, ast.Import):
            imported = {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported = {(node.module or "").split(".")[0]} if node.level == 0 else set()
        else:
            continue
        extra = imported - allowed
        if extra:
            raise PackageError(f"{name} imports {', '.join(sorted(extra))} at module level")


def entries(function: str) -> dict[str, bytes]:
    """Zip entry name -> content, checked, with the runbook map built now."""
    files = {name: (REPO / name).read_bytes() for name in sources(function)}
    try:
        files[RUNBOOK_MAP] = build_runbook_map.render(build_runbook_map.build()).encode("utf-8")
    except build_runbook_map.MapError as exc:
        raise PackageError(f"runbook map: {exc}") from None
    for name, data in files.items():
        if b"\r" in data:
            raise PackageError(f"{name} has a CR line end; the zip must not depend on the checkout")
        if name.endswith(".py"):
            check_module(name, data)
    return dict(sorted(files.items()))


def build_zip(function: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in entries(function).items():
            info = zipfile.ZipInfo(name, date_time=DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3  # Unix, so the mode below is read as one
            info.external_attr = MODE << 16
            archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    return buffer.getvalue()


def source_code_hash(data: bytes) -> str:
    """Base64 of the SHA-256, as Terraform's filebase64sha256()."""
    return base64.b64encode(hashlib.sha256(data).digest()).decode("ascii")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("function", choices=sorted(FUNCTIONS))
    parser.add_argument("--out", type=Path, help=f"zip path (default {OUT_DIR.relative_to(REPO).as_posix()}/<function name>.zip)")
    args = parser.parse_args(argv)
    try:
        data = build_zip(args.function)
    except PackageError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    out = (args.out or OUT_DIR / f"{FUNCTIONS[args.function]}.zip").resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        count = len(archive.namelist())
    shown = out.relative_to(REPO).as_posix() if out.is_relative_to(REPO) else out.name
    print(f"wrote {shown} ({len(data)} bytes, {count} files)")
    print(f"source_code_hash {source_code_hash(data)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

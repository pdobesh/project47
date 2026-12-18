"""Build and check the zip of the agent for AgentCore Runtime (decisions P2 and P3). Linux only.

    python3 tools/package_agent.py build [--out build/agent/agent.zip] [--stage DIR] [--uv uv]
    python3 tools/package_agent.py check build/agent/agent.zip
    python3 tools/package_agent.py import-check build/agent/agent.zip   # Linux arm64, Python 3.13

build
  1. uv installs agent/requirements-runtime.lock for aarch64-manylinux2014 and Python 3.13, binary
     wheels only and with hash checking, into a fresh staging folder.
  2. The agent's own files go next to the packages: runtime_app.py at the root (from agent/), the
     modules in AGENT_MODULES under agent/, and rl_common/*.py without the tests.
  3. The zip: entries in sorted order, every folder as an entry of its own, timestamp 1980-01-01
     00:00, mode 0755 for folders and for the scripts in bin/, 0644 for every other file, deflate
     level 9. Cache files (__pycache__, *.pyc) stay out. The first line of each script in bin/
     becomes "#!/usr/bin/env python3", because uv writes the absolute path of the build machine's
     interpreter there, which would make the zip depend on the machine.
  4. release.draft.json next to the zip (see draft()).
  Two builds of the same commit give the same SHA-256; package.yml builds twice and compares.

check
  The zip content test of P3: the entry file at the root, exactly the agent's own files, the five
  packages, the modes, the timestamps, the shebangs, no cache files, no Windows path separators.

import-check
  Unpacks the zip and imports runtime_app, the agent core and the five packages with `python -S`,
  so that nothing can come from the runner's site-packages, then checks that every imported
  third-party module was loaded from the unpacked zip. It proves that the wheels fit Linux arm64 and
  Python 3.13 before the service sees the zip.

The zip is never built on Windows (CLAUDE.md): `build` and `import-check` exit there.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))  # run as tools/package_agent.py: rl_common is one folder up

from agent.bedrock import MODEL_ID  # noqa: E402  (standard library and rl_common only)
from rl_common.texthash import file_sha256  # noqa: E402

LOCK = "agent/requirements-runtime.lock"
PYTHON_VERSION = "3.13"
PLATFORM = "aarch64-manylinux2014"
RUNTIME = "PYTHON_3_13"
ENTRY = "runtime_app.py"
# The agent modules the Runtime needs. A telemetry filter (O2) is added with Session B.
AGENT_MODULES = (
    "__init__.py", "answer.py", "core.py", "limits.py", "mcp_client.py", "model.py", "output.py",
    "prompts.py", "selfcheck.py", "strands_tools.py", "tools.py",
)  # fmt: skip
# Data files next to the code: the system prompt (A9) and the tool manifest (A6). Both are hashed
# into release.json; the manifest is the gateway's own schema file, so a new gateway tool shows up as
# a new hash.
DATA_FILES = {
    "agent/prompts/system.md": "agent/prompts/system.md",
    "gateway/tools.schema.json": "gateway/tools.schema.json",
}
# Import name -> distribution: the five packages the Runtime must find (requirements-runtime.in).
PACKAGES = {
    "strands": "strands-agents",
    "bedrock_agentcore": "bedrock-agentcore",
    "mcp": "mcp",
    "mcp_proxy_for_aws": "mcp-proxy-for-aws",
    "amazon.opentelemetry.distro": "aws-opentelemetry-distro",
}
S3_KEY = "agent/agent.zip"
OUT = REPO / "build" / "agent" / "agent.zip"
STAGE = REPO / "build" / "agent" / "stage"
DATE_TIME = (1980, 1, 1, 0, 0, 0)
FILE_MODE = 0o100644
SCRIPT_MODE = 0o100755
DIR_MODE = 0o040755
SHEBANG = b"#!/usr/bin/env python3"


class PackageError(Exception):
    pass


def own_files() -> dict[str, Path]:
    """Zip entry name -> repository file, for the agent's own code."""
    files = {ENTRY: REPO / "agent" / ENTRY}
    files.update({f"agent/{name}": REPO / "agent" / name for name in AGENT_MODULES})
    files.update({f"rl_common/{p.name}": p for p in (REPO / "rl_common").glob("*.py")})
    files.update({name: REPO / source for name, source in DATA_FILES.items()})
    return dict(sorted(files.items()))


def _require_linux() -> None:
    if not sys.platform.startswith("linux"):
        raise PackageError("the agent zip is built and checked on Linux only (WSL or the arm64 runner)")


def install(uv: str, stage: Path) -> None:
    """Install the locked packages for the Runtime into an empty staging folder."""
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)
    command = [
        uv, "pip", "install", "--quiet", "--require-hashes", "--only-binary", ":all:",
        "--python-version", PYTHON_VERSION, "--python-platform", PLATFORM,
        "--link-mode", "copy", "--target", str(stage), "-r", str(REPO / LOCK),
    ]  # fmt: skip
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        raise PackageError(f"uv pip install failed:\n{result.stderr[-4000:]}")


def add_own_files(stage: Path) -> None:
    for name, source in own_files().items():
        data = source.read_bytes()
        if b"\r" in data:
            raise PackageError(f"{name} has a CR line end; the zip must not depend on the checkout")
        target = stage / name
        if target.exists():
            raise PackageError(f"{name} is also in a package from the lock")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


def _skipped(parts: tuple[str, ...]) -> bool:
    return "__pycache__" in parts or parts[-1].endswith(".pyc")


def normalise_script(data: bytes) -> bytes:
    """Replace the first line of a script with the portable shebang."""
    if not data.startswith(b"#!"):
        return data
    _, newline, rest = data.partition(b"\n")
    return SHEBANG + newline + rest


def entries(stage: Path) -> dict[str, tuple[bytes | None, int]]:
    """Zip entry name -> (content, or None for a folder; mode), sorted, without cache files."""
    found: dict[str, tuple[bytes | None, int]] = {}
    for path in sorted(stage.rglob("*")):
        parts = path.relative_to(stage).parts
        if _skipped(parts):
            continue
        name = "/".join(parts)
        if path.is_symlink():
            raise PackageError(f"{name} is a symbolic link")
        if path.is_dir():
            found[name + "/"] = (None, DIR_MODE)
        elif parts[0] == "bin":
            found[name] = (normalise_script(path.read_bytes()), SCRIPT_MODE)
        else:
            found[name] = (path.read_bytes(), FILE_MODE)
    return dict(sorted(found.items()))


def build_zip(files: dict[str, tuple[bytes | None, int]]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, (data, mode) in files.items():
            info = zipfile.ZipInfo(name, date_time=DATE_TIME)
            info.create_system = 3  # Unix, so the mode below is read as one
            info.external_attr = mode << 16
            if data is None:
                info.external_attr |= 0x10  # MS-DOS folder flag
                archive.writestr(info, b"")
            else:
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    return buffer.getvalue()


def _expected_mode(name: str) -> int:
    if name.endswith("/"):
        return DIR_MODE
    return SCRIPT_MODE if name.startswith("bin/") else FILE_MODE


def check(data: bytes) -> list[str]:
    """Every problem of a built zip, as text. Empty means it passes the content test."""
    problems: list[str] = []
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        infos = archive.infolist()
        names = [info.filename for info in infos]
        if names != sorted(names):
            problems.append("entries are not in sorted order")
        if len(names) != len(set(names)):
            problems.append("an entry name appears twice")
        for info in infos:
            name = info.filename
            parts = name.rstrip("/").split("/")
            if "\\" in info.orig_filename:  # zipfile turns \ into / in filename on Windows
                problems.append(f"{info.orig_filename}: Windows path separator")
            if name.startswith("/") or ".." in parts:
                problems.append(f"{name}: path outside the zip root")
            if _skipped(tuple(parts)):
                problems.append(f"{name}: cache file")
            if info.date_time != DATE_TIME:
                problems.append(f"{name}: timestamp {info.date_time}")
            if info.create_system != 3 or info.external_attr >> 16 != _expected_mode(name):
                problems.append(f"{name}: mode {oct(info.external_attr >> 16)}, expected {oct(_expected_mode(name))}")
            if name.startswith("bin/") and not name.endswith("/"):
                if not archive.read(info).startswith(SHEBANG + b"\n"):
                    problems.append(f"{name}: shebang is not {SHEBANG.decode()}")
        present = set(names)
        if ENTRY not in present:
            problems.append(f"{ENTRY} is not at the zip root")
        own = {n for n in present if n.split("/")[0] in ("agent", "rl_common", "gateway") and not n.endswith("/")}
        expected = {n for n in own_files() if n != ENTRY}
        for name in sorted(expected - own):
            problems.append(f"{name}: missing")
        for name in sorted(own - expected):
            problems.append(f"{name}: not one of the agent's own files")
        for name in sorted(own | ({ENTRY} & present)):
            if b"\r" in archive.read(name):
                problems.append(f"{name}: CR line end")
        for package in PACKAGES:
            # amazon.opentelemetry.distro is a namespace package without __init__.py
            prefix = package.replace(".", "/") + "/"
            if not any(n.startswith(prefix) and n.endswith(".py") for n in present):
                problems.append(f"package {package} is missing")
    return problems


POLICY_DIR = "gateway/tests/rendered"


def policy_hash() -> str:
    """One hash of the four rendered Cedar policies (golden renders of gateway/policies/): the name and the
    text hash of each file in name order. The agent does not read them; the release names the policy set
    that was in the repository when the zip was built."""
    lines = [f"{path.name}:{file_sha256(path)}\n" for path in sorted((REPO / POLICY_DIR).glob("*.cedar"))]
    if not lines:
        raise PackageError(f"no rendered Cedar policy in {POLICY_DIR}")
    return hashlib.sha256("".join(lines).encode("utf-8")).hexdigest()


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=REPO, capture_output=True, text=True, check=True).stdout.strip()


def draft(data: bytes) -> dict:
    """release.draft.json: what release.json will hold except the version, the S3 version ID and the run
    that published it (tools/publish_zip.py adds those)."""
    sources = [path.relative_to(REPO).as_posix() for path in own_files().values()] + [LOCK]
    return {
        "git_sha": _git("rev-parse", "HEAD"),
        # true when a file that goes into the zip differs from the commit, an untracked one included
        "git_dirty": bool(_git("status", "--porcelain", "--untracked-files=all", "--", *sources)),
        "zip_sha256": hashlib.sha256(data).hexdigest(),
        # S3 reports a SHA-256 checksum in base64; the Terraform module compares it (decision T4)
        "zip_sha256_base64": base64.b64encode(hashlib.sha256(data).digest()).decode(),
        "zip_bytes": len(data),
        "s3_key": S3_KEY,
        "runtime": RUNTIME,
        "platform": PLATFORM,
        "lock_sha256": hashlib.sha256((REPO / LOCK).read_bytes()).hexdigest(),
        "prompt_hash": file_sha256(REPO / DATA_FILES["agent/prompts/system.md"]),
        "tool_manifest_hash": file_sha256(REPO / DATA_FILES["gateway/tools.schema.json"]),
        "policy_hash": policy_hash(),
        "model_id": MODEL_ID,
        "run_id": os.environ.get("GITHUB_RUN_ID"),
        "run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
    }


IMPORT_CHECK = """
import os, sys, sysconfig
import runtime_app, agent.core, agent.model, agent.output, agent.tools, agent.strands_tools, agent.prompts, rl_common.schema
for name in {packages!r}:
    __import__(name)
root = os.path.realpath(os.getcwd()) + os.sep
# The interpreter's own library folders: modules such as _sysconfigdata_* live there but are not in
# sys.stdlib_module_names. site-packages lies inside them and does not count as the library.
paths = sysconfig.get_paths()
stdlib = tuple(os.path.realpath(paths[key]) + os.sep for key in ("stdlib", "platstdlib"))
installed = tuple(os.path.realpath(paths[key]) + os.sep for key in ("purelib", "platlib"))
def from_zip_or_stdlib(path):
    path = os.path.realpath(path)
    return path.startswith(root) or (path.startswith(stdlib) and not path.startswith(installed))
outside = sorted(
    name for name, module in list(sys.modules.items())
    if getattr(module, "__file__", None)
    and name.split(".")[0] not in sys.stdlib_module_names
    and not from_zip_or_stdlib(module.__file__)
)
if outside:
    sys.exit("loaded from outside the zip: " + ", ".join(outside[:20]))
print(f"imported {{len(sys.modules)}} modules from the zip with Python {{sys.version.split()[0]}} on {{os.uname().machine}}")
"""


def import_check(zip_path: Path) -> str:
    _require_linux()
    if platform.machine() not in ("aarch64", "arm64") or sys.version_info[:2] != (3, 13):
        raise PackageError(f"import-check needs Linux arm64 and Python 3.13, not {platform.machine()} and {sys.version.split()[0]}")
    with tempfile.TemporaryDirectory() as folder:
        with zipfile.ZipFile(zip_path) as archive:
            archive.extractall(folder)
        env = {key: value for key, value in os.environ.items() if not key.startswith(("PYTHON", "AWS_"))}
        code = IMPORT_CHECK.format(packages=tuple(PACKAGES))
        result = subprocess.run([sys.executable, "-S", "-c", code], cwd=folder, env=env, capture_output=True, text=True)
    if result.returncode != 0:
        raise PackageError(f"import failed:\n{(result.stderr or result.stdout)[-4000:]}")
    return result.stdout.strip()


def build(out: Path, stage: Path, uv: str) -> dict:
    _require_linux()
    install(uv, stage)
    add_own_files(stage)
    data = build_zip(entries(stage))
    problems = check(data)
    if problems:
        raise PackageError("the zip fails its content test:\n" + "\n".join(problems[:50]))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    release = draft(data)
    (out.parent / "release.draft.json").write_text(json.dumps(release, indent=2) + "\n", encoding="utf-8")
    return release


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    build_cmd = commands.add_parser("build", help="build the zip and release.draft.json")
    build_cmd.add_argument("--out", type=Path, default=OUT)
    build_cmd.add_argument("--stage", type=Path, default=STAGE, help="staging folder, emptied first")
    build_cmd.add_argument("--uv", default="uv", help="the uv executable")
    for name in ("check", "import-check"):
        commands.add_parser(name).add_argument("zip", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "build":
            release = build(args.out.resolve(), args.stage.resolve(), args.uv)
            print(f"wrote {args.out} ({release['zip_bytes']} bytes) and release.draft.json")
            print(f"sha256 {release['zip_sha256']}")
        elif args.command == "check":
            problems = check(args.zip.read_bytes())
            for problem in problems:
                print(problem, file=sys.stderr)
            if problems:
                return 1
            print(f"{args.zip}: content test passed")
        else:
            print(import_check(args.zip))
    except PackageError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

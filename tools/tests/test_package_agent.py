"""tools/package_agent.py without uv and without a network (decisions P2 and P3).

The real build needs Linux and the arm64 wheels; package.yml runs it twice and compares the hashes.
These tests build zips from a small staging folder made here: the agent's own files plus one file
for each of the five packages and a script in bin/.
"""

from __future__ import annotations

import importlib.util
import io
import sys
import zipfile
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("package_agent_tool", Path(__file__).resolve().parent.parent / "package_agent.py")
pkg = importlib.util.module_from_spec(SPEC)
sys.modules["package_agent_tool"] = pkg
SPEC.loader.exec_module(pkg)


@pytest.fixture
def stage(tmp_path: Path) -> Path:
    folder = tmp_path / "stage"
    folder.mkdir()
    pkg.add_own_files(folder)
    for package in pkg.PACKAGES:
        path = folder / package.replace(".", "/") / "core.py"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"VALUE = 1\n")
    (folder / "bin").mkdir()
    (folder / "bin" / "opentelemetry-instrument").write_bytes(b"#!/home/runner/python3.13\nimport sys\n")
    (folder / "strands" / "__pycache__").mkdir()
    (folder / "strands" / "__pycache__" / "core.cpython-313.pyc").write_bytes(b"\x00")
    return folder


def zip_of(files: dict[str, tuple[bytes | None, int]]) -> bytes:
    """Like build_zip, but with every name written as given: on Windows, zipfile would turn \\ into /."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, (data, mode) in sorted(files.items()):
            info = zipfile.ZipInfo(name, date_time=pkg.DATE_TIME)
            info.filename = name
            info.create_system, info.external_attr = 3, mode << 16
            archive.writestr(info, data or b"")
    return buffer.getvalue()


def test_own_files_are_the_entry_the_core_and_rl_common_without_tests():
    names = list(pkg.own_files())
    assert names[-1] == "runtime_app.py" or "runtime_app.py" in names
    assert {n for n in names if n.startswith("agent/")} == {f"agent/{m}" for m in pkg.AGENT_MODULES} | {"agent/prompts/system.md"}
    assert "gateway/tools.schema.json" in names
    assert "rl_common/schema.py" in names
    assert not [n for n in names if "tests" in n or n.endswith(("local.py", "smoke.py", "bedrock.py"))]


def test_two_zips_of_one_stage_are_byte_identical(stage):
    assert pkg.build_zip(pkg.entries(stage)) == pkg.build_zip(pkg.entries(stage))


def test_the_zip_passes_its_content_test(stage):
    assert pkg.check(pkg.build_zip(pkg.entries(stage))) == []


def test_entries_have_fixed_time_modes_and_no_cache_files(stage):
    data = pkg.build_zip(pkg.entries(stage))
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        infos = {info.filename: info for info in archive.infolist()}
        assert not [n for n in infos if "__pycache__" in n or n.endswith(".pyc")]
        assert {info.date_time for info in infos.values()} == {pkg.DATE_TIME}
        assert infos["strands/"].external_attr >> 16 == 0o040755
        assert infos["bin/opentelemetry-instrument"].external_attr >> 16 == 0o100755
        assert infos["agent/core.py"].external_attr >> 16 == 0o100644
        assert archive.read("bin/opentelemetry-instrument") == b"#!/usr/bin/env python3\nimport sys\n"
        assert archive.read("agent/core.py") == (pkg.REPO / "agent" / "core.py").read_bytes()


def test_normalise_script_keeps_files_without_a_shebang():
    assert pkg.normalise_script(b"plain text\n") == b"plain text\n"
    assert pkg.normalise_script(b"#!/usr/bin/python3") == b"#!/usr/bin/env python3"


def mutate(stage: Path, change) -> list[str]:
    files = pkg.entries(stage)
    change(files)
    return pkg.check(zip_of(files))


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (lambda f: f.pop("runtime_app.py"), "runtime_app.py is not at the zip root"),
        (lambda f: f.pop("agent/limits.py"), "agent/limits.py: missing"),
        (lambda f: f.update({"agent/local.py": (b"x\n", pkg.FILE_MODE)}), "agent/local.py: not one of the agent's own files"),
        (lambda f: f.update({"agent/tests/test_core.py": (b"x\n", pkg.FILE_MODE)}), "agent/tests/test_core.py: not one of"),
        (lambda f: f.update({"strands/__pycache__/x.pyc": (b"\x00", pkg.FILE_MODE)}), "strands/__pycache__/x.pyc: cache file"),
        (lambda f: f.update({"strands\\evil.py": (b"x\n", pkg.FILE_MODE)}), "strands\\evil.py: Windows path separator"),
        (lambda f: f.update({"agent/core.py": (b"x = 1\r\n", pkg.FILE_MODE)}), "agent/core.py: CR line end"),
        (lambda f: f.update({"strands/core.py": (b"x\n", 0o100755)}), "strands/core.py: mode 0o100755"),
        (lambda f: f.update({"bin/opentelemetry-instrument": (b"#!/usr/bin/python3\n", pkg.SCRIPT_MODE)}), "shebang"),
        (lambda f: [f.pop(n) for n in list(f) if n.startswith("mcp_proxy_for_aws/")], "package mcp_proxy_for_aws is missing"),
        (
            lambda f: [f.pop(n) for n in list(f) if n.startswith("amazon/")],
            "package amazon.opentelemetry.distro is missing",
        ),
    ],
)
def test_the_content_test_finds_each_problem(stage, change, expected):
    problems = mutate(stage, change)
    assert any(expected in p for p in problems), problems


def test_a_wrong_timestamp_and_order_are_found(stage):
    files = pkg.entries(stage)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, (data, mode) in reversed(list(files.items())):
            info = zipfile.ZipInfo(name, date_time=(2026, 12, 16, 12, 0, 0))
            info.create_system, info.external_attr = 3, mode << 16
            archive.writestr(info, data or b"")
    problems = pkg.check(buffer.getvalue())
    assert "entries are not in sorted order" in problems
    assert any("timestamp (2026, 12, 16, 12, 0, 0)" in p for p in problems)


def test_a_cr_line_end_in_an_own_file_stops_the_build(tmp_path, monkeypatch):
    source = tmp_path / "runtime_app.py"
    source.write_bytes(b"x = 1\r\n")
    monkeypatch.setattr(pkg, "own_files", lambda: {"runtime_app.py": source})
    with pytest.raises(pkg.PackageError, match="CR line end"):
        pkg.add_own_files(tmp_path / "stage")


def test_a_symbolic_link_stops_the_build(stage):
    try:
        (stage / "link.py").symlink_to(stage / "runtime_app.py")
    except OSError:
        pytest.skip("this system does not allow symbolic links")
    with pytest.raises(pkg.PackageError, match="symbolic link"):
        pkg.entries(stage)


@pytest.mark.parametrize("command", [["build"], ["import-check", "agent.zip"]])
def test_build_and_import_check_refuse_windows(monkeypatch, capsys, command):
    monkeypatch.setattr(pkg.sys, "platform", "win32")
    assert pkg.main(command) == 2
    assert "Linux only" in capsys.readouterr().err


def test_import_check_needs_arm64_and_python_3_13(monkeypatch, capsys):
    monkeypatch.setattr(pkg.sys, "platform", "linux")
    monkeypatch.setattr(pkg.platform, "machine", lambda: "x86_64")
    assert pkg.main(["import-check", "agent.zip"]) == 2
    assert "needs Linux arm64 and Python 3.13" in capsys.readouterr().err


def test_check_command_reports_problems(stage, tmp_path, capsys):
    files = pkg.entries(stage)
    files.pop("runtime_app.py")
    path = tmp_path / "agent.zip"
    path.write_bytes(zip_of(files))
    assert pkg.main(["check", str(path)]) == 1
    assert "runtime_app.py is not at the zip root" in capsys.readouterr().err


def test_draft_names_the_zip_and_the_lock(stage, monkeypatch):
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    monkeypatch.setattr(pkg, "_git", lambda *args: "a" * 40 if args[0] == "rev-parse" else "")
    data = pkg.build_zip(pkg.entries(stage))
    release = pkg.draft(data)
    assert release["git_sha"] == "a" * 40 and release["git_dirty"] is False
    assert release["zip_bytes"] == len(data) and len(release["zip_sha256"]) == 64
    assert (release["s3_key"], release["runtime"], release["platform"]) == ("agent/agent.zip", "PYTHON_3_13", "aarch64-manylinux2014")
    assert release["run_id"] == "123"
    assert "version_id" not in release  # exists only after the upload (P4)


def test_draft_holds_the_hashes_that_terraform_and_the_runtime_compare(stage, monkeypatch):
    import base64

    monkeypatch.setattr(pkg, "_git", lambda *args: "a" * 40 if args[0] == "rev-parse" else "")
    data = pkg.build_zip(pkg.entries(stage))
    release = pkg.draft(data)
    # S3 reports the checksum in base64; the module infra/modules/agent-runtime compares it (T4)
    assert base64.b64decode(release["zip_sha256_base64"]).hex() == release["zip_sha256"]
    assert len(release["prompt_hash"]) == 64 and len(release["tool_manifest_hash"]) == 64
    assert len(release["policy_hash"]) == 64
    assert release["model_id"] == "amazon.nova-lite-v1:0"


def test_policy_hash_follows_the_rendered_policies(tmp_path, monkeypatch):
    folder = tmp_path / "gateway" / "tests" / "rendered"
    folder.mkdir(parents=True)
    (folder / "a.cedar").write_text("permit (principal, action, resource);\n", encoding="utf-8")
    monkeypatch.setattr(pkg, "REPO", tmp_path)
    first = pkg.policy_hash()
    (folder / "a.cedar").write_bytes(b"permit (principal, action, resource);\r\n")  # CRLF: same hash
    assert pkg.policy_hash() == first
    (folder / "b.cedar").write_text("forbid (principal, action, resource);\n", encoding="utf-8")
    assert pkg.policy_hash() != first
    for path in folder.glob("*.cedar"):
        path.unlink()
    with pytest.raises(pkg.PackageError):
        pkg.policy_hash()

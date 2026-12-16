"""tools/package_lambda.py: a reproducible zip with exactly the handler, rl_common and the runbook
map, which runs on its own without third-party packages (decision T5)."""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import io
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("package_lambda_tool", Path(__file__).resolve().parent.parent / "package_lambda.py")
pkg = importlib.util.module_from_spec(SPEC)
sys.modules["package_lambda_tool"] = pkg
SPEC.loader.exec_module(pkg)

EXPECTED = [
    "gateway/__init__.py",
    "gateway/functions/__init__.py",
    "gateway/functions/cases/__init__.py",
    "gateway/functions/cases/handler.py",
    "gateway/functions/common.py",
    "gateway/functions/tool_input.py",
    "gateway/runbook_map.json",
    "gateway/tools.schema.json",
    "rl_common/__init__.py",
    "rl_common/errors.py",
    "rl_common/evidence.py",
    "rl_common/policy.py",
    "rl_common/redact.py",
    "rl_common/schema.py",
]


@pytest.fixture(scope="module")
def built() -> bytes:
    return pkg.build_zip("cases")


def test_the_zip_holds_exactly_the_function_and_its_files(built):
    with zipfile.ZipFile(io.BytesIO(built)) as archive:
        assert archive.namelist() == EXPECTED
        for name in EXPECTED:
            if name != pkg.RUNBOOK_MAP:  # built, not copied: see the next test
                assert archive.read(name) == (pkg.REPO / name).read_bytes(), name


def test_two_builds_are_byte_identical_and_fixed_in_time_and_mode(built):
    assert pkg.build_zip("cases") == built
    with zipfile.ZipFile(io.BytesIO(built)) as archive:
        for info in archive.infolist():
            assert info.date_time == (1980, 1, 1, 0, 0, 0), info.filename
            assert info.external_attr >> 16 == 0o100644, info.filename
            assert info.compress_type == zipfile.ZIP_DEFLATED, info.filename


def test_the_runbook_map_in_the_zip_is_the_built_one(built):
    with zipfile.ZipFile(io.BytesIO(built)) as archive:
        packed = archive.read("gateway/runbook_map.json").decode("utf-8")
    assert packed == pkg.build_runbook_map.render(pkg.build_runbook_map.build())


def test_the_hash_is_what_terraform_filebase64sha256_gives(built):
    assert pkg.source_code_hash(built) == base64.b64encode(hashlib.sha256(built).digest()).decode()


def test_the_packed_handler_runs_alone_without_third_party_packages(built, tmp_path):
    """Unpacked into an empty folder, with boto3, botocore, yaml and jsonschema blocked, the handler
    finds its schema and runbook map and answers get_runbook; get_evidence needs S3 and is tested
    with a stub in gateway/tests."""
    with zipfile.ZipFile(io.BytesIO(built)) as archive:
        archive.extractall(tmp_path)
    code = (
        "import json, sys\n"
        "from types import SimpleNamespace as NS\n"
        f"sys.path.insert(0, {str(tmp_path)!r})\n"
        "for blocked in ('jsonschema', 'yaml', 'boto3', 'botocore'):\n"
        "    sys.modules[blocked] = None\n"
        "from gateway.functions.cases.handler import lambda_handler\n"
        "ctx = NS(client_context=NS(custom={'bedrockAgentCoreToolName': 'cases___get_runbook'}),\n"
        "         invoked_function_arn='arn:aws:lambda:eu-north-1:111122223333:function:rl-tool-cases')\n"
        "body = lambda_handler({'source': 'case:c001', 'alert': 'DatabaseBackupStale'}, ctx)\n"
        "print(json.dumps(body))\n"
    )
    done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, check=False, cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    body = json.loads(done.stdout.strip().splitlines()[-1])
    assert set(body) == {"text", "evidence_id", "truncated"}
    assert "`rerun_backup_job`" in body["text"]


def test_the_live_zip_holds_the_live_function_and_not_the_cases_one():
    names = sorted(pkg.entries("live"))
    assert names == sorted(n.replace("/cases/", "/live/") for n in EXPECTED)
    assert pkg.FUNCTIONS["live"] == "rl-tool-live"


def test_the_packed_live_handler_runs_alone_and_without_boto3_refuses_every_call(tmp_path):
    """Unpacked alone with boto3 blocked, the live handler imports, but it cannot read the kill switch:
    a read error means disabled (decision K1), so it fails closed instead of raising."""
    with zipfile.ZipFile(io.BytesIO(pkg.build_zip("live"))) as archive:
        archive.extractall(tmp_path)
    code = (
        "import json, sys\n"
        "from types import SimpleNamespace as NS\n"
        f"sys.path.insert(0, {str(tmp_path)!r})\n"
        "for blocked in ('jsonschema', 'yaml', 'boto3', 'botocore'):\n"
        "    sys.modules[blocked] = None\n"
        "from gateway.functions.live.handler import lambda_handler\n"
        "ctx = NS(client_context=NS(custom={'bedrockAgentCoreToolName': 'live___get_runbook'}),\n"
        "         invoked_function_arn='arn:aws:lambda:eu-north-1:111122223333:function:rl-tool-live')\n"
        "print(json.dumps(lambda_handler({'source': 'live', 'alert': 'DatabaseBackupStale'}, ctx)))\n"
    )
    done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, check=False, cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout.strip().splitlines()[-1]) == {"error": "agent disabled", "retryable": False}


@pytest.mark.parametrize(
    "source, message",
    [
        ("import boto3\n", "imports boto3 at module level"),
        ("from yaml import safe_load\n", "imports yaml at module level"),
        ("import os, requests.adapters\n", "imports requests at module level"),
    ],
)
def test_a_third_party_import_at_module_level_is_refused(source, message):
    with pytest.raises(pkg.PackageError, match=message):
        pkg.check_module("x.py", source.encode())


def test_imports_inside_a_function_and_relative_imports_are_allowed():
    pkg.check_module("x.py", b"from __future__ import annotations\nimport json\nfrom . import y\ndef f():\n    import boto3\n")


def test_a_cr_line_end_is_refused(monkeypatch):
    real = pkg.Path.read_bytes

    def crlf(self):
        data = real(self)
        return data.replace(b"\n", b"\r\n") if self.name == "tool_input.py" else data

    monkeypatch.setattr(pkg.Path, "read_bytes", crlf)
    with pytest.raises(pkg.PackageError, match="tool_input.py has a CR line end"):
        pkg.build_zip("cases")


def test_main_writes_the_zip_and_prints_its_hash(tmp_path, capsys):
    out = tmp_path / "f.zip"
    assert pkg.main(["cases", "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert f"source_code_hash {pkg.source_code_hash(out.read_bytes())}" in printed
    assert str(tmp_path) not in printed


def test_an_unknown_function_is_refused():
    with pytest.raises(pkg.PackageError, match="unknown function"):
        pkg.sources("shell")
    with pytest.raises(SystemExit):
        pkg.main(["shell"])

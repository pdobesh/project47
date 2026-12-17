"""Tests of tools/update_golden.py: parsing terraform test output and refusing unsafe role names."""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("update_golden_tool", Path(__file__).resolve().parent.parent / "update_golden.py")
update_golden = importlib.util.module_from_spec(SPEC)
sys.modules["update_golden_tool"] = update_golden
SPEC.loader.exec_module(update_golden)


def diagnostic(detail: str) -> str:
    return json.dumps({"type": "diagnostic", "diagnostic": {"summary": "Test assertion failed", "detail": detail}})


def test_reads_rendered_roles_from_the_failing_assertion():
    lines = [
        json.dumps({"type": "test_run", "@message": "run ... fail"}),
        diagnostic('Rendered roles differ: rl-triage. Rendered: {"rl-triage": {"path": "/"}}'),
        "not json",
    ]
    assert update_golden.rendered_roles(lines) == {"rl-triage": {"path": "/"}}


def test_resource_policies_have_their_own_marker():
    lines = [
        diagnostic('Rendered roles differ: rl-agent. Rendered: {"rl-agent": {"path": "/rl/"}}'),
        diagnostic('Rendered resource policies differ from their golden files: rl-transaction-search. '
                   'Rendered resource policies: {"rl-transaction-search": {"service": "logs"}}'),
    ]
    assert update_golden.rendered_roles(lines) == {"rl-agent": {"path": "/rl/"}}
    assert update_golden.rendered_roles(lines, "Rendered resource policies: ") == {"rl-transaction-search": {"service": "logs"}}
    assert set(update_golden.MARKERS.values()) == {"", "resource-policies", "parts", "managed"}


def test_parts_and_managed_policies_have_their_own_markers():
    lines = [
        diagnostic('Rendered: {"rl-agent": {"path": "/rl/"}}'),
        diagnostic('Policy parts differ. Rendered policy parts: {"rl-operator-agent": {"Version": "2012-10-17"}}'),
        diagnostic('Managed policies differ. Rendered managed policies: {"rl-agent-stack": {"path": "/rl/"}}'),
    ]
    assert update_golden.rendered_roles(lines) == {"rl-agent": {"path": "/rl/"}}
    assert update_golden.rendered_roles(lines, "Rendered policy parts: ") == {"rl-operator-agent": {"Version": "2012-10-17"}}
    assert update_golden.rendered_roles(lines, "Rendered managed policies: ") == {"rl-agent-stack": {"path": "/rl/"}}


def test_golden_path_accepts_a_role_name(tmp_path):
    assert update_golden.golden_path(tmp_path, "rl-gateway-cases") == (tmp_path / "rl-gateway-cases.json").resolve()


@pytest.mark.parametrize("name", [
    "../../../.claude/settings",
    "..\\..\\x",
    "rl-ok/../../x",
    "RL-upper",
    "settings",
    "rl-",
    "",
])
def test_golden_path_refuses_anything_else(tmp_path, name):
    with pytest.raises(ValueError):
        update_golden.golden_path(tmp_path, name)

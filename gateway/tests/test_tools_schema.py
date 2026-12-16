"""gateway/tools.schema.json, the one tool schema (decision T3), and the shared input checks."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from gateway.functions import tool_input
from rl_common.errors import ToolError
from rl_common.evidence import PROFILES

REPO = Path(__file__).resolve().parents[2]
SCHEMA = REPO / "gateway" / "tools.schema.json"
DOCUMENT = json.loads(SCHEMA.read_text(encoding="utf-8"))
# The keys of an AgentCore tool definition and of its schema definition: Terraform passes the file
# into the target's inline_payload as it is (Phase A5), so nothing else may appear.
TOOL_KEYS = {"name", "description", "inputSchema"}
SCHEMA_KEYS = {"type", "description", "properties", "required", "items"}


def test_two_tools_with_the_names_of_decision_t4():
    assert [tool["name"] for tool in DOCUMENT["tools"]] == ["get_evidence", "get_runbook"]
    for tool in DOCUMENT["tools"]:
        assert re.fullmatch(r"[a-z][a-z_]*", tool["name"]) and "___" not in tool["name"]


def test_only_keys_of_the_agentcore_tool_definition():
    assert set(DOCUMENT) == {"$comment", "tools"}
    for tool in DOCUMENT["tools"]:
        assert set(tool) == TOOL_KEYS and tool["description"]
        schema = tool["inputSchema"]
        assert set(schema) <= SCHEMA_KEYS and schema["type"] == "object"
        assert set(schema["required"]) <= set(schema["properties"])
        for name, spec in schema["properties"].items():
            assert set(spec) <= SCHEMA_KEYS, name
            assert spec["type"] == "string" and spec["description"], name


def test_both_tools_require_source_and_say_the_code_sets_it():
    """Decision S3: the code writes source into every call; A7 drops it from the model's spec."""
    for tool in DOCUMENT["tools"]:
        schema = tool["inputSchema"]
        assert "source" in schema["required"]
        assert "never by the model" in schema["properties"]["source"]["description"]


def test_the_profile_description_names_the_five_profiles_in_order():
    description = DOCUMENT["tools"][0]["inputSchema"]["properties"]["profile"]["description"]
    found = re.findall(r"\b(node_disk|node_kernel|k8s_workload|k8s_release|backup_status) \(", description)
    assert tuple(found) == PROFILES


def test_every_argument_has_an_error_code_and_a_rule():
    tools = tool_input.load_tools()
    for schema in tools.values():
        for argument in schema["properties"]:
            assert argument in tool_input.ARGUMENT_ERRORS
            assert argument == "source" or argument in tool_input.RULES


def test_an_argument_without_a_rule_stops_the_load(tmp_path):
    document = json.loads(SCHEMA.read_text(encoding="utf-8"))
    document["tools"][1]["inputSchema"]["properties"]["path"] = {"type": "string", "description": "x"}
    path = tmp_path / "tools.schema.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError, match="get_runbook.path"):
        tool_input.load_tools(path)


def _code(fn, *args) -> str | None:
    try:
        fn(*args)
    except ToolError as err:
        return err.code
    return None


def test_source_is_checked_before_the_other_arguments():
    schema = tool_input.load_tools()["get_evidence"]
    never = lambda value: False  # noqa: E731
    assert _code(tool_input.check_arguments, {"source": "x", "profile": "shell", "pod": ";"}, schema, never) == "bad_source"


def test_the_checked_arguments_are_returned_unchanged():
    schema = tool_input.load_tools()["get_evidence"]
    event = {"profile": "node_disk", "pod": "web-1", "source": "case:c001"}
    assert tool_input.check_arguments(event, schema, lambda v: True) == event


def test_the_checks_import_only_the_standard_library():
    code = (
        "import sys\n"
        f"sys.path.insert(0, {str(REPO)!r})\n"
        "for blocked in ('jsonschema', 'yaml', 'boto3', 'botocore'):\n"
        "    sys.modules[blocked] = None\n"
        "import gateway.functions.tool_input, gateway.functions.common\n"
        "import gateway.functions.cases.handler, gateway.functions.live.handler\n"
    )
    done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr

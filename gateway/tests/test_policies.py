"""The Cedar policy templates (PLAN.md, Phase B3, decisions C1 to C5).

The Python render equals the golden files that infra/tests/policies.tftest.hcl compares with
Terraform's render, so both renderers produce the same text. Then the shape of every permit:
one tool on one gateway, a principal check, a `source` test, the profile set where the tool has a
profile, and nothing else. The roles a policy names are checked against what IAM lets them reach
(bootstrap/'s golden role policies), so no permit is dead and none goes past IAM. Phase B4 asks
cedarpy for the decisions of the matrix.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from gateway.policies import render
from rl_common.evidence import PROFILES

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = json.loads((ROOT / "gateway" / "tools.schema.json").read_text(encoding="utf-8"))
TOOLS = {tool["name"]: tool["inputSchema"] for tool in SCHEMA["tools"]}
GOLDEN_ROLES = ROOT / "bootstrap" / "tests" / "golden"

# Who may call the tools of each gateway (PLAN.md, section 8). rl-apply holds InvokeGateway for
# policy creation and must stay out of every permit (matrix row 16).
CALLERS = {"cases": {"rl-triage", "rl-agent"}, "live": {"rl-agent"}}
SOURCE_TEST = {"cases": 'context.input.source like "case:c*"', "live": 'context.input.source == "live"'}

NAMES = render.policy_names()
ROLE_IN_ID = re.compile(r'principal\.id (==|like) "arn:aws:sts::111122223333:assumed-role/([a-z-]+)(/\*)?"')
INPUT_READ = re.compile(r"context\.input\.([A-Za-z_]+)")
INPUT_HAS = re.compile(r"context\.input has ([A-Za-z_]+)")


def rendered(name: str) -> str:
    return render.render_for_tests(name)


def tool_of(name: str) -> str:
    return name.split("_", 1)[1]


def test_there_is_one_policy_per_tool_and_gateway():
    assert NAMES == sorted(f"{target}_{tool}" for target in CALLERS for tool in TOOLS)


def test_the_infra_policy_list_names_every_template():
    source = (ROOT / "infra" / "policy_engine.tf").read_text(encoding="utf-8")
    block = source.split("policies = {", 1)[1].split("\n  }\n", 1)[0]
    assert sorted(re.findall(r"^\s+([a-z_]+)\s+= \{ gateway = \"([a-z]+)\"", block, re.M)) == [
        (name, render.target_of(name)) for name in NAMES
    ]


def test_the_golden_files_are_the_python_render():
    assert render.differences() == []


@pytest.mark.parametrize("name", NAMES)
def test_a_template_has_the_two_placeholders_and_no_other_template_syntax(name):
    text = render.template(name)
    assert set(re.findall(r"\$\{([^}]*)\}", text)) == {"account_id", "gateway_arn"}
    assert "%{" not in text and "$${" not in text
    assert text.count("${gateway_arn}") == 1


def test_a_template_with_another_placeholder_is_refused(monkeypatch):
    monkeypatch.setattr(render, "template", lambda name: 'permit (principal, action, resource == AgentCore::Gateway::"${gateway_arn}") when { "${region}" == "" };')
    with pytest.raises(ValueError, match="placeholders"):
        render.render("cases_get_runbook", account_id="111122223333", gateway_arn="arn")


def test_a_template_directive_is_refused(monkeypatch):
    monkeypatch.setattr(render, "template", lambda name: "%{ for x in y }${account_id}${gateway_arn}%{ endfor }")
    with pytest.raises(ValueError, match="directives"):
        render.render("cases_get_runbook", account_id="111122223333", gateway_arn="arn")


@pytest.mark.parametrize("name", NAMES)
def test_a_policy_is_one_permit_for_one_tool_on_one_gateway(name):
    text = rendered(name)
    target = render.target_of(name)
    head = (
        "permit (\n"
        "  principal is AgentCore::IamEntity,\n"
        f'  action == AgentCore::Action::"{target}___{tool_of(name)}",\n'
        f'  resource == AgentCore::Gateway::"{render.TEST_GATEWAY_ARNS[target]}"\n'
        ")\nwhen {\n"
    )
    assert text.startswith(head)
    assert text.endswith("\n};\n")
    assert text.count(";") == 1
    for word in ("forbid", "unless", "principal,", "action,", "resource,", "resource is", "action in", "principal in"):
        assert word not in text


@pytest.mark.parametrize("name", NAMES)
def test_the_when_clause_checks_the_caller_then_source_then_profile(name):
    target = render.target_of(name)
    body = rendered(name).split("when {\n", 1)[1].rsplit("\n};", 1)[0]
    caller, *rest = body.split("\n  )\n")
    assert caller.startswith("  (\n")
    conditions = [line.strip() for line in rest[0].splitlines()]
    expected = ["&& context.input has source", f"&& {SOURCE_TEST[target]}"]
    if "profile" in TOOLS[tool_of(name)]["properties"]:
        expected.append(f"&& {json.dumps(list(PROFILES))}.contains(context.input.profile)")
    assert conditions == expected


@pytest.mark.parametrize("name", NAMES)
def test_the_caller_check_names_exactly_the_gateways_roles_in_both_id_forms(name):
    text = rendered(name)
    caller = text.split("when {\n  (\n", 1)[1].split("\n  )\n", 1)[0]
    lines = [line.strip().removeprefix("|| ") for line in caller.splitlines()]
    matches = [ROLE_IN_ID.fullmatch(line) for line in lines]
    assert all(matches), lines
    forms = sorted((m.group(2), m.group(1), m.group(3) or "") for m in matches)
    roles = CALLERS[render.target_of(name)]
    assert forms == sorted([(role, "==", "") for role in roles] + [(role, "like", "/*") for role in roles])
    assert "rl-apply" not in text and "claude-ro" not in text


def test_the_profile_set_in_cedar_is_the_functions_profile_set():
    for name in NAMES:
        text = rendered(name)
        if "context.input.profile" in text:
            listed = re.search(r"\[([^\]]*)\]\.contains\(context\.input\.profile\)", text).group(1)
            assert tuple(json.loads(f"[{listed}]")) == PROFILES


@pytest.mark.parametrize("name", NAMES)
def test_a_policy_reads_only_its_tools_arguments_and_guards_the_optional_ones(name):
    text = rendered(name)
    schema = TOOLS[tool_of(name)]
    read = set(INPUT_READ.findall(text))
    guarded = set(INPUT_HAS.findall(text))
    assert read <= set(schema["properties"])
    assert guarded <= set(schema["properties"])
    assert read - set(schema["required"]) <= guarded
    assert "source" in guarded


@pytest.mark.parametrize("name", NAMES)
def test_every_role_a_policy_allows_reaches_that_gateway_through_iam(name):
    """A permit for a role IAM keeps away would be dead, and would hide a missing IAM grant."""
    target = render.target_of(name)
    pattern = f"arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/rl-tools-{target}-*"
    for role in CALLERS[target]:
        document = json.loads((GOLDEN_ROLES / f"{role}.json").read_text(encoding="utf-8"))
        resources = [
            resource
            for statement in document["inline_policies"][role]["Statement"]
            if "bedrock-agentcore:InvokeGateway" in (statement["Action"] if isinstance(statement["Action"], list) else [statement["Action"]])
            for resource in (statement["Resource"] if isinstance(statement["Resource"], list) else [statement["Resource"]])
        ]
        assert pattern in resources, f"{role} has no InvokeGateway on {pattern}"


def test_iam_keeps_rl_triage_away_from_the_live_gateway():
    document = json.loads((GOLDEN_ROLES / "rl-triage.json").read_text(encoding="utf-8"))
    text = json.dumps(document)
    assert "gateway/rl-tools-live" not in text


def test_the_check_command_reports_no_difference(capsys):
    assert render.main(["--check"]) == 0
    assert "4 policies, 0 differences" in capsys.readouterr().out

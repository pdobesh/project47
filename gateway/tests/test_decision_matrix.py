"""The offline decision matrix (Phase B4, brief step 14): every row of decision_matrix.yaml through the golden
role policies, the rendered Cedar policies in cedarpy and the tool function's input check. No AWS, no network.

The matrix shows that the policy does what these rows say. It does not show that the rows are complete.
"""

from __future__ import annotations

from collections import Counter
from types import SimpleNamespace

import pytest

from gateway.functions.cases import handler as cases_handler
from gateway.policies import render
from gateway.tests import matrix
from rl_common.errors import is_error

ROWS = matrix.load_rows()
PLAN_IDS = list(range(1, 23))  # PLAN.md section 8; row 23 is the plan's row 11 as written, see the YAML header
LAYERS = {"iam", "cedar", "function"}
PRINCIPALS = {"rl-triage", "rl-agent", "rl-apply", "claude-ro"}


def ids(row: dict) -> str:
    return f"row{row['id']}-{row['principal']}-{row['gateway']}-{row['tool']}"


def test_the_matrix_has_every_row_of_the_plan_and_well_formed_rows():
    assert len(ROWS) >= 20
    assert [row["id"] for row in ROWS] == PLAN_IDS + [23]
    for row in ROWS:
        assert set(row) == {"id", "principal", "gateway", "tool", "input", "expected", "layer"}, row["id"]
        assert row["principal"] in PRINCIPALS and row["gateway"] in {"cases", "live"} and row["tool"] in matrix.SCHEMAS
        assert row["layer"] in LAYERS and isinstance(row["input"], dict)
        assert row["expected"] in {"allow", "deny"} or row["expected"].startswith("error:")
        assert (row["layer"] == "function") == row["expected"].startswith("error:"), row["id"]
        assert (row["layer"] == "iam") <= (row["expected"] == "deny"), row["id"]


@pytest.mark.parametrize("with_session", [False, True], ids=["id-without-session", "id-with-session"])
@pytest.mark.parametrize("row", ROWS, ids=ids)
def test_each_row_is_decided_by_its_layer_in_both_forms_of_the_principal_id(row, with_session):
    """The id the gateway passes is read from a span in B5 (decision C4); until then both forms must agree."""
    assert matrix.decide(row, with_session=with_session) == (row["layer"], row["expected"])


@pytest.mark.parametrize("row", [row for row in ROWS if row["layer"] == "function"], ids=ids)
def test_a_function_row_is_what_the_real_handler_answers(row):
    """The row reaches the function through IAM and Cedar, and the handler itself gives the error code."""
    assert row["gateway"] == "cases"
    context = SimpleNamespace(
        client_context=SimpleNamespace(custom={"bedrockAgentCoreToolName": f"cases___{row['tool']}"}),
        invoked_function_arn=f"arn:aws:lambda:eu-north-1:{matrix.ACCOUNT}:function:rl-tool-cases",
    )
    body = cases_handler.lambda_handler(row["input"], context)
    assert is_error(body) and body["error"] == row["expected"].removeprefix("error:")


def test_the_matrix_uses_every_layer_every_caller_and_every_policy():
    assert {row["layer"] for row in ROWS} == LAYERS
    assert {row["principal"] for row in ROWS} == PRINCIPALS
    allowed = {(row["gateway"], row["tool"]) for row in ROWS if row["layer"] == "cedar" and row["expected"] == "allow"}
    assert allowed == {(render.target_of(name), name.split("_", 1)[1]) for name in render.policy_names()}


def test_the_matrix_denies_more_than_it_allows_from_each_side():
    """A guard against a matrix that only ever says yes."""
    counts = Counter((row["layer"], row["expected"] == "allow") for row in ROWS)
    assert counts[("cedar", False)] >= 5 and counts[("cedar", True)] >= 5 and counts[("iam", False)] >= 3


def test_rl_apply_passes_iam_and_is_stopped_by_cedar_row_16():
    """Why Cedar is needed: the apply role holds InvokeGateway for policy creation."""
    row = next(row for row in ROWS if row["id"] == 16)
    assert matrix.iam_allows("rl-apply", render.TEST_GATEWAY_ARNS["cases"])
    assert matrix.decide(row) == ("cedar", "deny")


def test_the_iam_reading_of_the_golden_roles():
    cases, live = render.TEST_GATEWAY_ARNS["cases"], render.TEST_GATEWAY_ARNS["live"]
    assert (matrix.iam_allows("rl-triage", cases), matrix.iam_allows("rl-triage", live)) == (True, False)
    assert (matrix.iam_allows("rl-agent", cases), matrix.iam_allows("rl-agent", live)) == (True, True)
    assert not matrix.iam_allows("claude-ro", cases) and not matrix.iam_allows("rl-plan", cases)
    assert not matrix.iam_allows("rl-triage", cases.replace("rl-tools-cases", "rl-other"))


def test_the_live_function_accepts_only_the_literal_live_source():
    """matrix.SOURCE_OK copies this rule; the handler's own source line must still say it."""
    text = (matrix.ROOT / "gateway" / "functions" / "live" / "handler.py").read_text(encoding="utf-8")
    assert 'source_ok=lambda value: value == "live"' in text


@pytest.mark.parametrize(
    "weakened_row, loosen",
    [
        (7, ("&& context.input.source like \"case:c*\"\n", "")),  # cases policy without its source test
        (10, ('  && ["node_disk", "node_kernel", "k8s_workload", "k8s_release", "backup_status"].contains(context.input.profile)\n', "")),
        (16, ("assumed-role/rl-triage\"", "assumed-role/rl-apply\"")),  # the apply role slipped into a permit
    ],
)
def test_a_weakened_policy_fails_the_matrix(monkeypatch, weakened_row, loosen):
    """Mutation check: the rows have teeth. Each edit lets a call through that its row says is denied."""
    row = next(row for row in ROWS if row["id"] == weakened_row)
    original = matrix.policies()
    old, new = loosen
    assert old in original, old
    monkeypatch.setattr(matrix, "policies", lambda: original.replace(old, new))
    assert matrix.decide(row) != (row["layer"], row["expected"])

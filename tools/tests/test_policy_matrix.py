"""tools/policy_matrix.py offline (Phase B6): the expectations, the log parser, and a run with fakes.

No AWS, no network: connect() and the CloudWatch Logs client are replaced."""

from __future__ import annotations

import asyncio
import json
import re
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from gateway.tests import matrix
from rl_common.evidence import evidence_id
from tools import policy_matrix as pm

ACCOUNT = "111122223333"
CASES = "https://rl-tools-cases-abcde12345.gateway.bedrock-agentcore.eu-north-1.amazonaws.com/mcp"
LIVE = CASES.replace("cases", "live")
ENDPOINTS = {"cases": CASES, "live": LIVE}
TRIAGE = f"arn:aws:sts::{ACCOUNT}:assumed-role/rl-triage"
RECORD = Path(__file__).resolve().parents[2] / "results" / "gateway" / "b5-policy-log-2026-12-17.json"


def rows() -> list[dict]:
    return matrix.load_rows()


def log_message(decision: str, principal: str = TRIAGE) -> str:
    """One application-log line in the shape B5 saw (results/gateway/b5-policy-log-2026-12-17.json)."""
    allowed = decision == "ALLOW"
    policy = {
        "decision": decision,
        "determiningPolicies": ["cases_get_evidence-abcde12345"] if allowed else [],
        "principal": {"entityType": "AgentCore::IamEntity", "entityId": principal},
        "latencyMs": 68,
    }
    if not allowed:
        policy["reason"] = "No policy applies to the request (denied by default)."
    log = "Policy evaluation completed" if allowed else "Policy evaluation denied request"
    return json.dumps({"resource_arn": "x", "body": {"log": log, "policy": policy}})


# --- what each row should give -----------------------------------------------------------------


def test_every_row_has_an_expectation_that_agrees_with_the_offline_matrix_in_both_modes():
    for row in rows():
        layer, outcome = matrix.decide(row)
        code = matrix.function_error(row)
        for mode in ("LOG_ONLY", "ENFORCE"):
            expected = pm.expectation(row, mode)
            if layer != "iam" and pm.missing_required(row):
                assert expected == {"decision": "DENY", "response": "denied"}, row["id"]  # see the next test
            elif layer == "iam":
                assert expected == {"decision": None, "response": "iam_denied"}, row["id"]
            elif layer == "cedar" and outcome == "deny":
                answer = "denied" if mode == "ENFORCE" else (f"error:{code}" if code else "ok")
                assert expected == {"decision": "DENY", "response": answer}, (row["id"], mode)
            elif layer == "function":
                assert expected == {"decision": "ALLOW", "response": outcome}, row["id"]
            else:
                assert expected == {"decision": "ALLOW", "response": "ok"}, row["id"]


def test_a_deny_still_reaches_the_function_in_log_only_and_stops_at_the_gateway_in_enforce():
    row = next(r for r in rows() if r["id"] == 7)  # source "live" on the cases gateway
    assert pm.expectation(row, "LOG_ONLY") == {"decision": "DENY", "response": "error:bad_source"}
    assert pm.expectation(row, "ENFORCE") == {"decision": "DENY", "response": "denied"}


def test_a_call_without_a_required_field_is_refused_by_the_gateway_in_either_mode():
    """Seen live in B6 (row 8): the gateway validates the input schema before the function runs."""
    missing = [r for r in rows() if pm.missing_required(r)]
    assert [r["id"] for r in missing] == [8]
    for mode in ("LOG_ONLY", "ENFORCE"):
        assert pm.expectation(missing[0], mode) == {"decision": "DENY", "response": "denied"}


def test_the_iam_rows_have_no_decision_because_the_connection_is_refused_first():
    for row_id in (13, 14, 15):
        row = next(r for r in rows() if r["id"] == row_id)
        assert pm.expectation(row, "LOG_ONLY") == {"decision": None, "response": "iam_denied"}


def test_a_profile_runs_only_the_rows_of_its_own_principal():
    modes = {"cases": "LOG_ONLY", "live": "ENFORCE"}
    triage = pm.plan_rows(rows(), "rl-triage", modes)
    assert [i["id"] for i in triage if "expected" in i] == [r["id"] for r in rows() if r["principal"] == "rl-triage"]
    assert all(i["not_run"].startswith("the row is for ") for i in triage if "expected" not in i)
    assert [i["id"] for i in pm.plan_rows(rows(), "claude-ro", modes) if "expected" in i] == [15]


@pytest.mark.parametrize(
    ("arn", "principal"),
    [
        (f"arn:aws:sts::{ACCOUNT}:assumed-role/rl-triage/session-1", "rl-triage"),
        (f"arn:aws:iam::{ACCOUNT}:user/claude-ro", "claude-ro"),
        (f"arn:aws:iam::{ACCOUNT}:user/path/claude-ro", "claude-ro"),
    ],
)
def test_the_principal_is_read_from_the_caller_arn(arn, principal):
    assert pm.principal_of(arn) == principal


def test_a_caller_that_is_not_a_role_or_a_user_is_refused():
    with pytest.raises(pm.MatrixFailed):
        pm.principal_of(f"arn:aws:iam::{ACCOUNT}:root")


# --- the log -----------------------------------------------------------------------------------


def test_the_events_are_read_in_order_from_the_shape_seen_in_b5():
    saved = json.loads(RECORD.read_text(encoding="utf-8"))["events"]
    messages = [log_message(e["decision"], principal=e["principal"]["entityId"].replace("<account>", ACCOUNT)) for e in saved]
    noise = ["not json", json.dumps({"body": {"log": "Started processing request"}}), json.dumps({"body": "text"})]
    events = pm.parse_events(noise[:1] + messages + noise[1:])
    assert [e["decision"] for e in events] == [e["decision"] for e in saved] == ["ALLOW", "DENY", "DENY"]
    assert events[0]["determining_policies"] == ["cases_get_evidence-<suffix>"]
    assert events[1]["reason"] == "No policy applies to the request (denied by default)."


def test_a_message_whose_log_text_and_decision_disagree_is_not_an_event():
    wrong = json.loads(log_message("ALLOW"))
    wrong["body"]["policy"]["decision"] = "DENY"
    assert pm.parse_events([json.dumps(wrong)]) == []


@pytest.mark.parametrize(
    ("entity", "ok"),
    [
        (TRIAGE, True),
        (TRIAGE + "/session-1", False),
        (f"arn:aws:sts::{ACCOUNT}:assumed-role/rl-agent", False),
        (f"arn:aws:iam::{ACCOUNT}:role/rl-triage", False),
        (None, False),
    ],
)
def test_only_the_role_arn_without_a_session_name_counts_as_the_caller(entity, ok):
    assert pm.principal_is_role_without_session(entity, "rl-triage") is ok


# --- a run with fakes -------------------------------------------------------------------------------


def text_result(payload: object, is_error: bool = False) -> SimpleNamespace:
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=json.dumps(payload))], is_error=is_error, structured_content=None)


def evidence_body(text: str = "node_filesystem_avail_bytes 1") -> dict:
    return {"text": text, "evidence_id": evidence_id(text), "truncated": False}


class FakeClient:
    def __init__(self, answer) -> None:
        self.answer = answer
        self.calls: list[tuple[str, dict]] = []

    async def call_tool(self, name: str, arguments: dict) -> object:
        self.calls.append((name, arguments))
        return self.answer(name, arguments)


class FakeLogs:
    def __init__(self, messages: list[str]) -> None:
        self.messages = messages

    def start_query(self, **kwargs) -> dict:
        return {"queryId": "q"}

    def get_query_results(self, queryId: str) -> dict:  # noqa: N803 - boto3's name
        return {"status": "Complete", "results": [[{"field": "@message", "value": m}] for m in self.messages]}


def fake_connect(client: FakeClient, refusal: tuple[int, ...] = (403,)):
    @asynccontextmanager
    async def connect(endpoint: str, profile: str, refused: list[int] | None = None, kind: str = "cases"):
        assert kind == ("live" if endpoint == LIVE else "cases")
        if endpoint == LIVE:
            if refused is not None:
                refused.extend(refusal)
            raise RuntimeError("403 Forbidden")
        yield client

    return connect


def answer_like_log_only(name: str, arguments: dict) -> object:
    """The function's own answers, as in LOG_ONLY: the policy changes nothing."""
    tool = name.split("___", 1)[1]
    row = next(r for r in rows() if r["gateway"] == "cases" and r["tool"] == tool and r["input"] == arguments)
    if pm.missing_required(row):  # the gateway's own schema check, before the function
        return SimpleNamespace(content=[SimpleNamespace(type="text", text="ValidationException - Missing required field(s)")], is_error=True, structured_content=None)
    code = matrix.function_error(row)
    return text_result({"error": code, "retryable": False}) if code else text_result(evidence_body())


def planned_for_triage(mode: str = "LOG_ONLY") -> list[dict]:
    return pm.plan_rows(rows(), "rl-triage", {"cases": mode, "live": "ENFORCE"})


def log_for(planned: list[dict]) -> list[str]:
    return [log_message(i["expected"]["decision"]) for i in planned if "expected" in i and i["gateway"] == "cases"]


def run(planned, client, logs):
    return asyncio.run(pm.run("rl-triage", planned, ENDPOINTS, logs, fake_connect(client), wait=0))


def test_a_run_that_behaves_as_expected_passes_every_row():
    planned = planned_for_triage()
    client = FakeClient(answer_like_log_only)
    out = run(planned, client, FakeLogs(log_for(planned)))
    ran = [r for r in out if "expected" in r]
    assert [r["id"] for r in ran] == [r["id"] for r in rows() if r["principal"] == "rl-triage"]
    assert all(r["passed"] for r in ran), [(r["id"], r["expected"], r["observed"]) for r in ran if not r["passed"]]
    assert len(client.calls) == sum(1 for r in ran if r["gateway"] == "cases")
    live = [r for r in ran if r["gateway"] == "live"]
    assert live and {r["observed"]["response"] for r in live} == {"iam_denied"}
    assert all(r["observed"]["http_status"] == 403 for r in live)


def test_the_calls_carry_the_rows_own_arguments_and_the_target_prefix():
    planned = planned_for_triage()
    client = FakeClient(answer_like_log_only)
    run(planned, client, FakeLogs(log_for(planned)))
    assert {name for name, _ in client.calls} <= {"cases___get_evidence", "cases___get_runbook"}
    assert [args for _, args in client.calls] == [r["input"] for r in rows() if r["principal"] == "rl-triage" and r["gateway"] == "cases"]


def test_a_row_that_gets_another_response_or_decision_fails():
    planned = planned_for_triage()
    # the function lets everything through: rows 7 to 10 get "ok" where bad_source or bad_profile is expected
    out = run(planned, FakeClient(lambda n, a: text_result(evidence_body())), FakeLogs(log_for(planned)))
    failed = {r["id"] for r in out if "expected" in r and not r["passed"]}
    assert {7, 8, 9, 10}.issubset(failed) and 1 not in failed
    # the policy engine says ALLOW for a call that should be denied (row 7 is the 7th call)
    messages = log_for(planned)
    messages[6] = log_message("ALLOW")
    out = run(planned, FakeClient(answer_like_log_only), FakeLogs(messages))
    assert next(r for r in out if r["id"] == 7)["passed"] is False


def test_an_event_that_names_another_caller_fails_the_row():
    planned = planned_for_triage()
    messages = log_for(planned)
    messages[0] = log_message("ALLOW", principal=f"arn:aws:sts::{ACCOUNT}:assumed-role/rl-agent")
    out = run(planned, FakeClient(answer_like_log_only), FakeLogs(messages))
    assert next(r for r in out if r["id"] == 1)["passed"] is False


def test_a_different_number_of_log_events_than_calls_fails_the_run():
    planned = planned_for_triage()
    with pytest.raises(pm.MatrixFailed, match="policy events"):
        run(planned, FakeClient(answer_like_log_only), FakeLogs(log_for(planned)[:-1]))


def test_what_the_caller_got_is_classified_without_keeping_the_text():
    refused = SimpleNamespace(content=[SimpleNamespace(type="text", text="denied by policy")], is_error=True, structured_content=None)
    assert pm.classify(refused)["response"] == "denied"
    assert pm.classify(text_result({"error": "bad_source", "retryable": False})) == {"response": "error:bad_source"}
    assert pm.classify(text_result({"text": "t"}))["response"] == "malformed"
    good = pm.classify(text_result(evidence_body("abc")))
    assert good["response"] == "ok" and good["evidence_id"] == evidence_id("abc") and "abc" not in json.dumps(good)


def test_a_connection_that_iam_lets_in_is_not_reported_as_iam_denied():
    class Client:
        async def list_tools(self):
            return SimpleNamespace(tools=[])

    @asynccontextmanager
    async def connect(endpoint, profile, refused=None, kind="cases"):
        yield Client()

    assert asyncio.run(pm.refused_connection(connect, LIVE, "rl-triage", "live"))["response"] == "ok"


def test_the_report_is_masked_and_keeps_no_evidence_text():
    planned = planned_for_triage()
    out = run(planned, FakeClient(answer_like_log_only), FakeLogs(log_for(planned)))
    caller = f"arn:aws:sts::{ACCOUNT}:assumed-role/rl-triage/s1"
    document = pm.report("rl-triage", caller, {"cases": "LOG_ONLY", "live": "ENFORCE"}, out)
    text = json.dumps(document)
    assert not re.search(r"(?<![0-9A-Za-z])\d{12}(?![0-9A-Za-z])", text)
    assert "node_filesystem_avail_bytes" not in text
    assert document["summary"] == {"run": 15, "passed": 15, "not_run": 8}  # rows 1 to 14 and 23


def test_save_names_the_file_by_date_and_the_cases_mode(tmp_path):
    document = {"date": "2026-12-18", "modes": {"cases": "ENFORCE", "live": "ENFORCE"}}
    assert pm.save(document, tmp_path).name == "matrix-2026-12-18-enforce.json"


def test_dry_run_prints_every_row_and_calls_no_aws(capsys, monkeypatch):
    monkeypatch.setattr(pm, "lookup_gateways", lambda: pytest.fail("no AWS in a dry run"))
    assert pm.main(["--dry-run"]) == 0
    assert len(capsys.readouterr().out.strip().splitlines()) == len(rows()) == 23
    assert pm.main(["--dry-run", "--cases-mode", "ENFORCE"]) == 0
    assert "response denied" in capsys.readouterr().out


def test_the_log_group_name_fits_the_resource_policy_of_bootstrap():
    for gateway in ("cases", "live"):
        assert re.fullmatch(
            r"/aws/vendedlogs/bedrock-agentcore/gateway/APPLICATION_LOGS/rl-tools-(cases|live)",
            pm.LOG_GROUP.format(gateway=gateway),
        )

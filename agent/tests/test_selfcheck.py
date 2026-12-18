"""agent.selfcheck (decision A8): rows 17 to 22 as rl-agent, with a fake gateway client. No AWS, no network."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("anyio", reason="the agent packages are not in requirements-ci.txt")

from agent import selfcheck  # noqa: E402
from rl_common.errors import error_body  # noqa: E402
from rl_common.evidence import evidence_id  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
CASES = "https://rl-tools-cases-abcde12345.gateway.bedrock-agentcore.eu-north-1.amazonaws.com/mcp"
LIVE = CASES.replace("cases", "live")
ENV = {"RL_GATEWAY_URL": LIVE, "RL_CASES_GATEWAY_URL": CASES}
TEXT = "df -h: /dev/nvme0n1p1 100% /var"


def text_result(body: dict, is_error: bool = False) -> SimpleNamespace:
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=json.dumps(body))], is_error=is_error, structured_content=None)


def ok_result() -> SimpleNamespace:
    return text_result({"text": TEXT, "evidence_id": evidence_id(TEXT), "truncated": False})


class RpcError(Exception):
    """What the MCP SDK raises for a JSON-RPC error: a code and a message."""

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code, self.message = code, message


class FakeClient:
    def __init__(self, answer):
        self.answer = answer
        self.calls: list[tuple[str, dict]] = []

    async def call_tool(self, name: str, arguments: dict):
        self.calls.append((name, arguments))
        return self.answer(name, arguments)


def fake_connect(answer, refuse: tuple[str, ...] = ()):
    """A connect() that serves one FakeClient per call; `refuse` lists gateways whose connection fails."""
    clients: list[tuple[str, str | None, FakeClient]] = []

    @asynccontextmanager
    async def connect(endpoint, profile, refused=None, kind="cases"):
        if kind in refuse:
            raise RuntimeError(f"403 Forbidden for {endpoint}")
        client = FakeClient(answer)
        clients.append((kind, profile, client))
        yield client

    connect.clients = clients
    return connect


def allow_then_deny(name: str, arguments: dict):
    """The answers the matrix expects: the function answers rows 17, 18, 19 and 22, Cedar refuses 20 and 21."""
    if arguments.get("source") == "case:c001" and name.startswith("live___"):
        return text_result({"error": "denied by policy"}, is_error=True)
    if arguments.get("profile") == "shell":
        raise RpcError(-32002, "Tool call not allowed due to policy enforcement")
    return ok_result()


def rows_of(document: dict) -> dict[int, dict]:
    return {row["id"]: row for row in document["rows"]}


def test_the_rows_are_rows_17_to_22_of_the_decision_matrix_file():
    yaml = pytest.importorskip("yaml")
    matrix = yaml.safe_load((REPO / "gateway" / "tests" / "decision_matrix.yaml").read_text(encoding="utf-8"))["rows"]
    file_rows = [row for row in matrix if row["principal"] == "rl-agent"]
    assert [row["id"] for row in file_rows] == [17, 18, 19, 20, 21, 22]
    assert len(selfcheck.ROWS) == len(file_rows)
    for mine, theirs in zip(selfcheck.ROWS, file_rows):
        assert mine["id"] == theirs["id"] and mine["principal"] == theirs["principal"]
        assert (mine["gateway"], mine["tool"], mine["input"]) == (theirs["gateway"], theirs["tool"], theirs["input"])
        assert mine["decision"] == ("ALLOW" if theirs["expected"] == "allow" else "DENY")


def test_all_six_rows_pass_with_the_expected_answers():
    connect = fake_connect(allow_then_deny)
    document = selfcheck.run(ENV, connect)
    assert document["summary"] == {"run": 6, "passed": 6, "not_run": 0}
    assert [row["id"] for row in document["rows"]] == [17, 18, 19, 20, 21, 22]
    rows = rows_of(document)
    assert [rows[i]["observed"]["decision"] for i in range(17, 23)] == ["ALLOW", "ALLOW", "ALLOW", "DENY", "DENY", "ALLOW"]
    assert rows[17]["observed"]["evidence_id"] == evidence_id(TEXT)
    assert "text" not in rows[17]["observed"], "the evidence text is never part of the result"


def test_the_calls_are_the_rows_as_the_role_of_the_runtime_with_source_from_the_row():
    connect = fake_connect(allow_then_deny)
    selfcheck.run(ENV, connect)
    assert [(kind, profile) for kind, profile, _ in connect.clients] == [("cases", None), ("live", None)]
    sent = [(name, arguments) for _, _, client in connect.clients for name, arguments in client.calls]
    assert sent == [
        ("cases___get_evidence", {"source": "case:c001", "profile": "node_disk"}),
        ("cases___get_runbook", {"source": "case:c001", "alert": "NodeFilesystemAlmostFull"}),
        ("live___get_evidence", {"source": "live", "profile": "node_disk"}),
        ("live___get_evidence", {"source": "case:c001", "profile": "node_disk"}),
        ("live___get_evidence", {"source": "live", "profile": "shell"}),
        ("live___get_runbook", {"source": "live", "alert": "NodeFilesystemAlmostFull"}),
    ]


def test_an_error_body_of_the_function_passes_an_allow_row_and_is_noted():
    def answer(name, arguments):
        if name == "live___get_evidence" and arguments["source"] == "live" and arguments["profile"] == "node_disk":
            return text_result(error_body("no_target"))
        return allow_then_deny(name, arguments)

    document = selfcheck.run(ENV, fake_connect(answer))
    row = rows_of(document)[19]
    assert row["passed"] and row["observed"]["response"] == "error:no_target" and row["observed"]["decision"] == "ALLOW"
    assert "IAM and Cedar allowed" in row["note"]
    assert document["summary"]["passed"] == 6


def test_a_deny_row_that_gets_a_result_fails():
    def answer(name, arguments):
        return ok_result()  # row 20 and 21 should have been refused

    document = selfcheck.run(ENV, fake_connect(answer))
    rows = rows_of(document)
    assert [rows[i]["passed"] for i in range(17, 23)] == [True, True, True, False, False, True]
    assert document["summary"] == {"run": 6, "passed": 4, "not_run": 0}


def test_an_allow_row_that_is_refused_fails():
    def answer(name, arguments):
        raise RpcError(-32002, "Tool call not allowed due to policy enforcement")

    document = selfcheck.run(ENV, fake_connect(answer))
    rows = rows_of(document)
    assert [rows[i]["passed"] for i in range(17, 23)] == [False, False, False, True, True, False]


def test_a_malformed_answer_is_neither_allow_nor_deny():
    def answer(name, arguments):
        return text_result({"text": TEXT, "evidence_id": "0" * 64, "truncated": False})  # not the hash of the text

    document = selfcheck.run(ENV, fake_connect(answer))
    row = rows_of(document)[17]
    assert row["observed"]["response"] == "malformed" and row["observed"]["decision"] is None and not row["passed"]


def test_a_gateway_that_refuses_the_connection_fails_its_rows_and_not_the_others():
    document = selfcheck.run(ENV, fake_connect(allow_then_deny, refuse=("cases",)))
    rows = rows_of(document)
    assert [rows[i]["observed"]["response"] for i in (17, 18)] == ["unreachable", "unreachable"]
    assert [rows[i]["passed"] for i in range(17, 23)] == [False, False, True, True, True, True]
    assert "abcde12345" not in json.dumps(document), "only the exception type is kept, never its text with the endpoint"


def test_a_broken_connection_in_a_call_is_unreachable_with_the_type_only():
    def answer(name, arguments):
        raise ConnectionResetError(f"peer reset {LIVE}")

    document = selfcheck.run(ENV, fake_connect(answer))
    row = rows_of(document)[19]
    assert row["observed"] == {"response": "unreachable", "detail": "ConnectionResetError", "decision": None}
    assert LIVE not in json.dumps(document)


def test_strings_in_the_result_are_masked():
    def answer(name, arguments):
        return text_result({"error": "denied for 111122223333 at rl-tools-live-abcde12345"}, is_error=True)

    document = selfcheck.run(ENV, fake_connect(answer))
    text = json.dumps(document)
    assert "111122223333" not in text and "abcde12345" not in text
    assert "<account>" in text


@pytest.mark.parametrize(
    "env",
    [
        {"RL_GATEWAY_URL": LIVE},
        {"RL_CASES_GATEWAY_URL": CASES},
        {"RL_GATEWAY_URL": LIVE, "RL_CASES_GATEWAY_URL": LIVE},
        {"RL_GATEWAY_URL": CASES, "RL_CASES_GATEWAY_URL": CASES},
        {"RL_GATEWAY_URL": LIVE, "RL_CASES_GATEWAY_URL": "https://example.com/mcp"},
    ],
)
def test_a_missing_or_wrong_endpoint_is_a_value_error_and_nothing_is_called(env):
    connect = fake_connect(allow_then_deny)
    with pytest.raises(ValueError):
        selfcheck.run(env, connect)
    assert connect.clients == []


# --- through the Runtime's entry point ------------------------------------------------------------------

from agent import runtime_app  # noqa: E402


def test_the_selfcheck_mode_returns_the_release_data_and_the_document(monkeypatch):
    for name, value in {**ENV, "RL_RELEASE": "2026.12.18-1", "RL_PROMPT_HASH": "f" * 64}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(selfcheck.mcp_client, "connect", fake_connect(allow_then_deny))
    answer = runtime_app.invoke({"mode": "selfcheck"})
    assert answer["mode"] == "selfcheck" and answer["release"] == "2026.12.18-1" and answer["prompt_hash"] == "f" * 64
    assert answer["summary"] == {"run": 6, "passed": 6, "not_run": 0}


def test_the_selfcheck_mode_without_the_cases_url_is_a_config_error(monkeypatch):
    monkeypatch.setenv("RL_GATEWAY_URL", LIVE)
    monkeypatch.delenv("RL_CASES_GATEWAY_URL", raising=False)
    assert runtime_app.invoke({"mode": "selfcheck"}) == {"error": "config", "retryable": False}

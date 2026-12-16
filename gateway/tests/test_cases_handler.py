"""The cases tool function on the recorded evidence, with a stubbed S3 client and a fake Lambda
context: no AWS, no network, no boto3 (Phase A4)."""

from __future__ import annotations

import io
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent.corpus import load_case, load_case_map
from gateway.functions import common
from gateway.functions.cases import handler
from rl_common.errors import is_error
from rl_common.evidence import LIMIT_CHARS, PROFILES, evidence_id
from rl_common.schema import RUNBOOK_STEPS

REPO = Path(__file__).resolve().parents[2]
CASES = REPO / "cases"
NUMBERS: dict[str, str] = {entry.number: case for case, entry in load_case_map(CASES).items()}  # number -> case
ACCOUNT = "111122223333"
BUCKET = f"rl-evidence-{ACCOUNT}-eu-north-1"
FUNCTION_ARN = f"arn:aws:lambda:eu-north-1:{ACCOUNT}:function:rl-tool-cases"
# Fragments of the fake secrets seeded in the corpus (ADR 0002); none may leave the function.
SEEDED_FRAGMENTS = ("AKIA", "EXAMPLEKEY", "Winter" + "2026", "@example.com", "eyJhbGci" + "OiJIUzI1NiIsInR5cCI6")


class ClientError(Exception):
    """Shaped like botocore's ClientError: the code is in response["Error"]["Code"]."""

    def __init__(self, code: str):
        super().__init__(code)
        self.response = {"Error": {"Code": code, "Message": "stub"}}


class FakeS3:
    """Serves cases/<number>/<profile>.txt from the committed case files, as upload_evidence.py put them."""

    def __init__(self, error: Exception | None = None, body: bytes | None = None):
        self.error = error
        self.body = body
        self.calls: list[dict] = []

    def get_object(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        if self.body is not None:
            return {"Body": io.BytesIO(self.body)}
        match = re.fullmatch(r"cases/(c[0-9]{3})/([a-z0-9_]+)\.txt", kwargs["Key"])
        path = CASES / NUMBERS.get(match.group(1), "missing") / f"{match.group(2)}.txt" if match else None
        if kwargs["Bucket"] != BUCKET or kwargs["ExpectedBucketOwner"] != ACCOUNT or path is None or not path.is_file():
            raise ClientError("AccessDenied")  # what S3 says to a role without s3:ListBucket
        return {"Body": io.BytesIO(path.read_bytes())}


def context(tool: str = "cases___get_evidence", arn: str = FUNCTION_ARN, custom: object = "default"):
    if custom == "default":
        custom = {"bedrockAgentCoreToolName": tool, "bedrockAgentCoreGatewayId": "rl-tools-cases-abc"}
    return SimpleNamespace(client_context=SimpleNamespace(custom=custom), invoked_function_arn=arn)


@pytest.fixture
def s3(monkeypatch):
    fake = FakeS3()
    monkeypatch.setattr(handler, "_S3", fake)
    monkeypatch.setenv("EVIDENCE_BUCKET", BUCKET)
    return fake


@pytest.fixture
def runbooks(monkeypatch, tmp_path):
    import build_runbook_map  # tools/ is on sys.path through _tools_on_path

    path = tmp_path / "runbook_map.json"
    path.write_text(build_runbook_map.render(build_runbook_map.build()), encoding="utf-8")
    monkeypatch.setattr(common, "RUNBOOK_MAP_PATH", path)
    monkeypatch.setattr(common, "_RUNBOOKS", None)
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def _tools_on_path(monkeypatch):
    monkeypatch.syspath_prepend(str(REPO / "tools"))


def evidence(source: str, profile: str, **extra) -> dict:
    return handler.lambda_handler({"source": source, "profile": profile, **extra}, context())


# --- recorded evidence --------------------------------------------------------------------------


def test_every_case_and_profile_returns_what_the_local_agent_gets(s3):
    """Same text and evidence ID as agent.corpus, so a local run and a gateway run agree (A4, S2)."""
    assert len(NUMBERS) == 15
    for number, name in NUMBERS.items():
        local = load_case(CASES / name)
        for profile in PROFILES:
            body = evidence(f"case:{number}", profile)
            assert body == local[profile].result(), f"{number}/{profile}"
            assert body["evidence_id"] == evidence_id(body["text"])
            assert len(body["text"]) <= LIMIT_CHARS


def test_no_seeded_secret_appears_in_any_returned_text(s3):
    """The A4 checkpoint: the bucket holds the seeded fakes unredacted; the function returns none."""
    raw = "\n".join((CASES / name / f"{p}.txt").read_text(encoding="utf-8") for name in NUMBERS.values() for p in PROFILES)
    returned = "\n".join(evidence(f"case:{n}", p)["text"] for n in NUMBERS for p in PROFILES)
    for fragment in SEEDED_FRAGMENTS:
        assert fragment in raw, f"{fragment} is not seeded any more; the test would prove nothing"
        assert fragment not in returned, fragment
    assert "[REDACTED:" in returned


def test_the_read_names_the_bucket_the_key_and_the_functions_own_account(s3):
    evidence("case:c007", "node_kernel")
    assert s3.calls == [{"Bucket": BUCKET, "Key": "cases/c007/node_kernel.txt", "ExpectedBucketOwner": ACCOUNT}]


def test_a_valid_pod_is_accepted_and_changes_nothing(s3):
    assert evidence("case:c003", "k8s_workload", pod="orders-api-6f9c7d8b5-x2k9p") == evidence("case:c003", "k8s_workload")


def test_an_unknown_case_number_is_not_found(s3):
    assert evidence("case:c999", "node_disk") == {"error": "not_found", "retryable": False}


# --- input checks (decision S5, decision matrix rows 7-12) ---------------------------------------


@pytest.mark.parametrize(
    "event, code",
    [
        ({"source": "case:../live/x", "profile": "node_disk"}, "bad_source"),  # row 11
        ({"source": "live", "profile": "node_disk"}, "bad_source"),  # row 7
        ({"profile": "node_disk"}, "bad_source"),  # row 8
        ({"source": "c001", "profile": "node_disk"}, "bad_source"),  # row 9
        ({"source": "case:c001\n", "profile": "node_disk"}, "bad_source"),
        ({"source": " case:c001", "profile": "node_disk"}, "bad_source"),
        ({"source": "case:C001", "profile": "node_disk"}, "bad_source"),
        ({"source": "case:c0001", "profile": "node_disk"}, "bad_source"),
        ({"source": ["case:c001"], "profile": "node_disk"}, "bad_source"),
        ({"source": "case:c001", "profile": "shell"}, "bad_profile"),  # row 10
        ({"source": "case:c001"}, "bad_profile"),
        ({"source": "case:c001", "profile": "node_disk\n"}, "bad_profile"),
        ({"source": "case:c001", "profile": "node_disk", "pod": "a;rm -rf /"}, "bad_pod"),  # row 12
        ({"source": "case:c001", "profile": "node_disk", "pod": ""}, "bad_pod"),
        ({"source": "case:c001", "profile": "node_disk", "pod": "a" * 64}, "bad_pod"),
        ({"source": "case:c001", "profile": "node_disk", "pod": "Orders"}, "bad_pod"),
        ({"source": "case:c001", "profile": "node_disk", "pod": 7}, "bad_pod"),
        ({"source": "case:c001", "profile": "node_disk", "command": "id"}, "bad_input"),
        ({"source": "live", "profile": "shell", "extra": 1}, "bad_input"),
    ],
)
def test_bad_input_ends_with_its_error_and_never_reaches_s3(s3, event, code):
    body = handler.lambda_handler(event, context())
    assert body == {"error": code, "retryable": False}
    assert is_error(body)
    assert s3.calls == []


@pytest.mark.parametrize("event", [None, "case:c001", ["case:c001", "node_disk"], 1])
def test_an_event_that_is_not_an_object_is_bad_input(s3, event):
    assert handler.lambda_handler(event, context()) == {"error": "bad_input", "retryable": False}


@pytest.mark.parametrize(
    "ctx",
    [
        context(tool="live___get_evidence"),
        context(tool="cases___run_command"),
        context(tool="get_evidence"),
        context(tool="cases__get_evidence"),
        context(tool="cases___get_evidence___x"),
        context(custom={}),
        context(custom=None),
        SimpleNamespace(client_context=None, invoked_function_arn=FUNCTION_ARN),
        SimpleNamespace(invoked_function_arn=FUNCTION_ARN),
    ],
)
def test_a_tool_this_function_does_not_serve_is_unknown_tool(s3, ctx):
    assert handler.lambda_handler({"source": "case:c001", "profile": "node_disk"}, ctx) == {"error": "unknown_tool", "retryable": False}
    assert s3.calls == []


# --- S3 failures -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "error, code",
    [
        (ClientError("NoSuchKey"), "not_found"),
        (ClientError("AccessDenied"), "not_found"),
        (ClientError("SlowDown"), "unavailable"),
        (ClientError("InternalError"), "unavailable"),
        (ClientError("ExpiredToken"), "unavailable"),
    ],
)
def test_s3_client_errors_become_error_bodies(monkeypatch, s3, error, code, capsys):
    s3.error = error
    body = evidence("case:c001", "node_disk")
    assert body["error"] == code and is_error(body)
    log = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert log["outcome"] == code and log["s3_error"] == error.response["Error"]["Code"]


def test_a_connection_error_from_botocore_is_unavailable(s3):
    timeout = type("ReadTimeoutError", (Exception,), {"__module__": "botocore.exceptions"})
    s3.error = timeout("read timed out")
    assert evidence("case:c001", "node_disk") == {"error": "unavailable", "retryable": True}


def test_any_other_exception_is_a_bug_and_raises(s3):
    s3.error = KeyError("Body")
    with pytest.raises(KeyError):
        evidence("case:c001", "node_disk")


def test_an_object_the_upload_could_not_have_written_raises(s3):
    s3.body = b"x" * (handler.MAX_OBJECT_BYTES + 1)
    with pytest.raises(ValueError, match="larger than"):
        evidence("case:c001", "node_disk")
    s3.body = b"\xff\xfe not utf-8"
    with pytest.raises(UnicodeDecodeError):
        evidence("case:c001", "node_disk")


def test_a_deployment_without_the_bucket_or_an_account_raises(s3, monkeypatch):
    monkeypatch.delenv("EVIDENCE_BUCKET")
    with pytest.raises(KeyError):
        evidence("case:c001", "node_disk")
    monkeypatch.setenv("EVIDENCE_BUCKET", BUCKET)
    with pytest.raises(ValueError, match="no account"):
        handler.lambda_handler({"source": "case:c001", "profile": "node_disk"}, context(arn="arn:aws:lambda:eu-north-1::function:x"))


# --- get_runbook ---------------------------------------------------------------------------------


def runbook(alert: object, source: object = "case:c001") -> dict:
    return handler.lambda_handler({"source": source, "alert": alert}, context(tool="cases___get_runbook"))


def test_a_known_alert_returns_its_runbook_with_url_and_id(s3, runbooks):
    for alert, entry in runbooks.items():
        body = runbook(alert)
        assert set(body) == {"text", "evidence_id", "truncated"}
        assert body["text"].startswith(f"Runbook for alert {alert}\nURL: {entry['url']}\n\n# {alert}\n")
        assert body["evidence_id"] == evidence_id(body["text"]) and body["truncated"] is False
    assert s3.calls == []


def test_each_runbook_step_of_schema_2_is_named_by_exactly_one_runbook(s3, runbooks):
    texts = [runbook(alert)["text"] for alert in runbooks]
    for step in RUNBOOK_STEPS:
        assert sum(f"`{step}`" in text for text in texts) == 1, step


@pytest.mark.parametrize(
    "alert, source, code",
    [
        ("NoSuchAlert", "case:c001", "not_found"),
        ("nodefilesystemalmostfull", "case:c001", "not_found"),
        ("Node Filesystem", "case:c001", "bad_alert"),
        ("NodeFilesystemAlmostFull\n", "case:c001", "bad_alert"),
        ("", "case:c001", "bad_alert"),
        (None, "case:c001", "bad_alert"),
        ("NodeFilesystemAlmostFull", "live", "bad_source"),
    ],
)
def test_runbook_errors(s3, runbooks, alert, source, code):
    assert runbook(alert, source)["error"] == code


# --- the local stand-in of the agent (agent.tools.LocalGateway, Phase A7) -----------------------


LOCAL_EVENTS = [  # each one an expected error
    {"source": "case:c999", "profile": "node_disk"},
    {"source": "live", "profile": "node_disk"},
    {"source": "case:c001", "profile": "shell"},
    {"source": "case:c001", "profile": "node_disk", "pod": "a;rm -rf /"},
    {"source": "case:c001", "profile": "node_disk", "extra": "x"},
    {"source": "case:c001"},
    {"profile": "node_disk"},
    {"source": 1, "profile": "node_disk"},
    ["node_disk"],
]
LOCAL_RUNBOOK_EVENTS = [
    {"source": "case:c001", "alert": "NoSuchAlert"},
    {"source": "case:c001", "alert": "Node Filesystem"},
    {"source": "case:c001"},
    {"source": "live", "alert": "KubePodOOMKilled"},
]


def test_the_agent_s_local_tools_answer_exactly_as_the_function(s3, runbooks):
    """A replay serves the tools locally: every body must be the one the gateway gave (S2, S4)."""
    from agent.tools import LocalGateway

    local = LocalGateway(CASES)
    for number in NUMBERS:
        for profile in PROFILES:
            event = {"source": f"case:{number}", "profile": profile}
            assert local.call("get_evidence", dict(event)) == evidence(**event), f"{number}/{profile}"
    for alert in runbooks:
        assert local.call("get_runbook", {"source": "case:c001", "alert": alert}) == runbook(alert), alert
    with_pod = {"source": "case:c001", "profile": "node_disk", "pod": "orders-api-6f9c7d8b5-x2k9p"}
    assert local.call("get_evidence", dict(with_pod)) == evidence(**with_pod)
    for event in LOCAL_EVENTS:
        expected = handler.lambda_handler(event, context())
        assert local.call("get_evidence", event) == expected and is_error(expected), event
    for event in LOCAL_RUNBOOK_EVENTS:
        expected = handler.lambda_handler(event, context(tool="cases___get_runbook"))
        assert local.call("get_runbook", event) == expected and is_error(expected), event
    assert local.call("delete_namespace", {"source": "case:c001"}) == handler.lambda_handler(
        {"source": "case:c001"}, context(tool="cases___delete_namespace"))


def test_a_damaged_runbook_map_raises(s3, runbooks, monkeypatch, tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text('{"NodeFilesystemAlmostFull": {"url": "u"}}', encoding="utf-8")
    monkeypatch.setattr(common, "RUNBOOK_MAP_PATH", bad)
    monkeypatch.setattr(common, "_RUNBOOKS", None)
    with pytest.raises(ValueError, match="not a map"):
        runbook("NodeFilesystemAlmostFull")


# --- the log line ----------------------------------------------------------------------------------


def test_the_log_line_has_the_outcome_but_never_the_text_or_a_rejected_argument(s3, capsys):
    ok = evidence("case:c001", "backup_status")  # backup-01: the seeded key pair and e-mail
    evidence("case:c001", "node_disk", pod="a;rm -rf /")
    lines = [json.loads(line) for line in capsys.readouterr().out.strip().splitlines()]
    assert lines[0] == {
        "target": "cases",
        "tool": "get_evidence",
        "source": "case:c001",
        "profile": "backup_status",
        "outcome": "ok",
        "evidence_id": ok["evidence_id"],
        "truncated": ok["truncated"],
        "redactions": lines[0]["redactions"],
    }
    assert sum(lines[0]["redactions"].values()) >= 3
    # The arguments are logged only once all of them passed; a rejected call names its code alone.
    assert lines[1] == {"target": "cases", "tool": "get_evidence", "outcome": "bad_pod"}
    printed = json.dumps(lines)
    assert ok["text"][:200] not in printed and "rm -rf" not in printed
    for fragment in SEEDED_FRAGMENTS:
        assert fragment not in printed


def test_the_function_serves_exactly_the_tools_of_the_schema():
    assert set(handler.HANDLERS) == set(common.tool_schemas(handler.HANDLERS))

"""rl_common.evidence: redact before the cut, never more than 4,000 characters, ID = sha256 of the text."""

import hashlib
import json
import random

import pytest

from rl_common import evidence
from rl_common.evidence import LIMIT_CHARS, MAX_LINE_CHARS, PROFILES, evidence_id, prepare, unknown_ids

# AWS documentation example key ID (ADR 0002): safe to commit, must never survive in any part.
EXAMPLE_KEY_ID = "AKIAIOSFODNN7EXAMPLE"


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_short_text_is_returned_as_is():
    ev = prepare("Filesystem  Size  Used\n/dev/nvme1n1  200G  200G\n")
    assert ev.text == "Filesystem  Size  Used\n/dev/nvme1n1  200G  200G"
    assert ev.truncated is False
    assert ev.redactions == {}


def test_text_carries_no_line_numbers():
    assert prepare("one line").text == "one line"


def test_evidence_id_is_sha256_of_exactly_the_returned_text():
    ev = prepare("Restart Count:  5\nLast State:  Terminated\n  Reason:  OOMKilled\n")
    body = ev.result()
    assert body["evidence_id"] == sha256(body["text"]) == evidence_id(ev.text)
    assert len(body["evidence_id"]) == 64


def test_result_body_has_exactly_the_three_keys_of_decision_s4():
    body = prepare("x").result()
    assert set(body) == {"text", "evidence_id", "truncated"}
    assert json.loads(json.dumps(body)) == body


def test_empty_text():
    ev = prepare("")
    assert ev.text == ""
    assert ev.evidence_id == sha256("")
    assert ev.truncated is False


@pytest.mark.parametrize("raw", ["a\r\nb\r\n", "a\rb", "a\nb", "a\nb\n"])
def test_line_ends_do_not_change_the_id(raw):
    assert prepare(raw).evidence_id == sha256("a\nb")


def test_same_input_same_result():
    raw = "\n".join(f"line {n} " + "x" * (n % 70) for n in range(500))
    assert prepare(raw) == prepare(raw)


def test_secret_is_redacted_and_counted():
    ev = prepare(f"export AWS_ACCESS_KEY_ID={EXAMPLE_KEY_ID}\nops@example.com\n")
    assert EXAMPLE_KEY_ID not in ev.text
    assert "[REDACTED:aws-key-id]" in ev.text
    assert ev.redactions == {"aws-key-id": 1, "email": 1}


def test_long_text_keeps_head_and_tail_with_one_marker():
    lines = [f"{n:04d} " + "y" * 45 for n in range(200)]
    ev = prepare("\n".join(lines))
    assert ev.truncated is True
    assert len(ev.text) <= LIMIT_CHARS
    out = ev.text.split("\n")
    assert out[0] == lines[0]
    assert out[-1] == lines[-1]
    markers = [n for n, line in enumerate(out) if line.startswith("[... ") and line.endswith(" cut ...]")]
    assert len(markers) == 1
    head, tail = out[: markers[0]], out[markers[0] + 1 :]
    assert head and tail
    assert head == lines[: len(head)]
    assert tail == lines[len(lines) - len(tail) :]
    assert out[markers[0]] == f"[... {200 - len(head) - len(tail)} lines ({(200 - len(head) - len(tail)) * 51} characters) cut ...]"


def test_text_of_exactly_the_limit_is_not_cut():
    raw = "\n".join(["z" * 999] * 3 + ["z" * MAX_LINE_CHARS])
    assert len(raw) == LIMIT_CHARS
    ev = prepare(raw)
    assert ev.text == raw
    assert ev.truncated is False


def test_long_line_is_capped_and_marked_truncated():
    ev = prepare("w" * 1500)
    assert ev.truncated is True
    assert ev.text == "w" * MAX_LINE_CHARS + " [... 500 characters cut]"


def test_secret_at_the_line_cap_does_not_survive_in_part():
    # Cut first and the cap would keep "AKIA" plus a few characters of the key. Redaction runs first.
    ev = prepare("x" * (MAX_LINE_CHARS - 5) + EXAMPLE_KEY_ID)
    assert "AKIA" not in ev.text
    assert EXAMPLE_KEY_ID[:8] not in ev.text


def test_secret_in_the_last_line_of_the_head_is_redacted_not_split():
    filler = "\n".join("f" * 99 for _ in range(28))  # 2,800 characters with line breaks
    key_line = "k" * 70 + " " + EXAMPLE_KEY_ID  # fits the 2,900-character head only once redacted
    raw = filler + "\n" + key_line + "\n" + "\n".join("t" * 99 for _ in range(40))
    ev = prepare(raw)
    out = ev.text.split("\n")
    assert ev.truncated is True
    assert out[28] == "k" * 70 + " [REDACTED:aws-key-id]"
    assert "AKIA" not in ev.text


def test_the_limit_holds_for_many_shapes():
    rng = random.Random(46)
    widths = [0, 1, 50, 999, 1000, 1001, 2500, 5000]
    for _ in range(300):
        lines = ["v" * rng.choice(widths) for _ in range(rng.randint(0, 60))]
        raw = "\n".join(lines)
        ev = prepare(raw)
        assert len(ev.text) <= LIMIT_CHARS, [len(line) for line in lines]
        assert ev.evidence_id == sha256(ev.text)
        untouched = raw[:-1] if raw.endswith("\n") else raw  # only a final line break is dropped
        assert ev.truncated == (ev.text != untouched)


def test_unknown_ids_keeps_order_and_accepts_any_iterable():
    a, b, c = sha256("a"), sha256("b"), sha256("c")
    assert unknown_ids([c, a, b, c], iter([a, b])) == [c, c]
    assert unknown_ids([a], {a}) == []
    assert unknown_ids([], []) == []


def test_profiles_are_the_five_of_decision_x1():
    assert PROFILES == ("node_disk", "node_kernel", "k8s_workload", "k8s_release", "backup_status")


def test_the_cut_leaves_room_for_the_marker():
    # Head and tail budgets plus the longest marker this code can write stay under the limit.
    longest_marker = len("[... 9999999999 lines (9999999999 characters) cut ...]")
    assert evidence.HEAD_CHARS + evidence.TAIL_CHARS + longest_marker <= LIMIT_CHARS

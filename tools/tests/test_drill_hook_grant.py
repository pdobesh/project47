"""The test hook of the Brief 9 loop drill in the golden file of the live tool's role: it may read
/rl/drill/tool-fault and nothing more, and the agent role never names it. No AWS, no network."""

from __future__ import annotations

import json
from pathlib import Path

BOOTSTRAP = Path(__file__).resolve().parents[2] / "bootstrap"
HOOK = "arn:aws:ssm:eu-north-1:111122223333:parameter/rl/drill/tool-fault"
STATEMENT = {"Sid": "ReadDrillToolFault", "Effect": "Allow", "Action": "ssm:GetParameter", "Resource": HOOK}


def statements(role: str) -> list[dict]:
    golden = json.loads((BOOTSTRAP / "tests" / "golden" / f"{role}.json").read_text(encoding="utf-8"))
    return golden["inline_policies"][role]["Statement"]


def test_the_live_tool_may_read_the_hook_and_nothing_more():
    assert [s for s in statements("rl-tool-live") if HOOK in json.dumps(s)] == [STATEMENT]


def test_the_template_renders_to_the_same_statement():
    text = (BOOTSTRAP / "policies" / "rl-tool-live.json.tftpl").read_text(encoding="utf-8")
    for name, value in (("partition", "aws"), ("region", "eu-north-1"), ("account_id", "111122223333")):
        text = text.replace("${" + name + "}", value)
    assert STATEMENT in json.loads(text.replace("${evidence_bucket}", "bucket"))["Statement"]


def test_the_agent_role_never_names_the_hook():
    assert "tool-fault" not in (BOOTSTRAP / "tests" / "golden" / "rl-agent.json").read_text(encoding="utf-8")

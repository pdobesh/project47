import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

from mask import GATEWAY_ID, IPV4, REQUEST_ID, mask

MASK_PY = Path(__file__).resolve().parents[1] / "mask.py"
MCP_CLIENT = Path(__file__).resolve().parents[2] / "agent" / "mcp_client.py"
# Built at run time, so that no 12-digit literal sits in this file.
FAKE_ID = "9" * 6 + "8" * 6


def test_masks_arn_and_bucket_name():
    text = f"arn:aws:iam::{FAKE_ID}:role/rl/ci/rl-ci-agent-plan and tfstate-{FAKE_ID}-eu-north-1"
    assert mask(text) == "arn:aws:iam::<account-id>:role/rl/ci/rl-ci-agent-plan and tfstate-<account-id>-eu-north-1"


def test_known_account_id_is_replaced_inside_longer_digit_runs():
    assert mask(f"x7{FAKE_ID}7x", FAKE_ID) == "x7<account-id>7x"


def test_long_digit_runs_are_hidden_without_the_account_id():
    assert mask(f"id 1{FAKE_ID} end") == "id <number> end"


def test_shorter_numbers_stay():
    text = "GitHub user 354404008, 15.0 builds, 2026-12-14, 12345678901, provider 6.75.0, version 1.17.0"
    assert mask(text) == text


def test_a_plan_text_with_account_id_gateway_suffix_request_id_and_address_comes_out_masked():
    text = "\n".join([
        f"  + role_arn = \"arn:aws:iam::{FAKE_ID}:role/rl/rl-agent\"",
        "  + gateway  = \"arn:aws:bedrock-agentcore:eu-north-1:ACCT:gateway/rl-tools-live-ab12cd34ef\"",
        "  + url      = \"https://rl-tools-live-ab12cd34ef.gateway.bedrock-agentcore.eu-north-1.amazonaws.com/mcp\"",
        "Error: x-amzn-RequestId: 6f1c2d3e-4a5b-4c6d-8e7f-0123456789ab (node 10.20.30.40)",
    ]).replace("ACCT", FAKE_ID)
    assert mask(text).splitlines() == [
        '  + role_arn = "arn:aws:iam::<account-id>:role/rl/rl-agent"',
        '  + gateway  = "arn:aws:bedrock-agentcore:eu-north-1:<account-id>:gateway/rl-tools-live-<suffix>"',
        '  + url      = "https://rl-tools-live-<suffix>.gateway.bedrock-agentcore.eu-north-1.amazonaws.com/mcp"',
        "Error: x-amzn-RequestId: <request-id> (node <ip>)",
    ]


def test_request_id_ending_in_twelve_digits_is_masked_as_a_whole():
    # The last group is twelve digits: the account rule must not get to it first.
    assert mask("id 6f1c2d3e-4a5b-4c6d-8e7f-012345678901 end") == "id <request-id> end"


def test_addresses_inside_longer_dotted_numbers_stay():
    assert mask("a 10.0.0.1 b 1.2.3.4.5 c") == "a <ip> b 1.2.3.4.5 c"


def test_rejects_an_account_id_that_is_not_12_digits():
    with pytest.raises(ValueError):
        mask("x", "1234")


def _patterns_of_mcp_client():
    tree = ast.parse(MCP_CLIENT.read_text(encoding="utf-8"))
    found = {}
    for node in ast.walk(tree):
        if (isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
                and isinstance(node.value, ast.Call) and node.value.args
                and isinstance(node.value.args[0], ast.Constant)):
            found[node.targets[0].id] = node.value.args[0].value
    return found


def test_patterns_are_those_of_the_agent_mask():
    theirs = _patterns_of_mcp_client()
    assert REQUEST_ID.pattern == theirs["_REQUEST_ID"]
    assert GATEWAY_ID.pattern == theirs["_GATEWAY_ID"]
    assert IPV4.pattern == theirs["_IPV4"]


def test_cli_reads_stdin_and_uses_env():
    env = dict(os.environ, MASK_ACCOUNT_ID=FAKE_ID)
    out = subprocess.run(
        [sys.executable, str(MASK_PY)], input=f"bucket tfstate-{FAKE_ID}-eu-north-1 at 10.0.0.1\n",
        capture_output=True, text=True, env=env, check=True,
    ).stdout
    assert out == "bucket tfstate-<account-id>-eu-north-1 at <ip>\n"


def test_cli_masks_files(tmp_path):
    path = tmp_path / "plan.txt"
    path.write_text(f"role {FAKE_ID}\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != "MASK_ACCOUNT_ID"}
    out = subprocess.run([sys.executable, str(MASK_PY), str(path)], capture_output=True, text=True, env=env,
                         check=True).stdout
    assert out == "role <account-id>\n"


def test_cli_refuses_a_bad_env_value():
    env = dict(os.environ, MASK_ACCOUNT_ID="abc")
    result = subprocess.run([sys.executable, str(MASK_PY)], input="x", capture_output=True, text=True, env=env)
    assert result.returncode == 2


def test_an_ip_address_at_the_end_of_a_sentence_is_masked():
    assert "54.1.2.3" not in mask("the node answered from 54.1.2.3.")
    assert "54.1.2.3" not in mask("from 54.1.2.3, then 10.0.0.1/24")
    assert "1.0.0.5.6" in mask("version 1.0.0.5.6 is not an address")

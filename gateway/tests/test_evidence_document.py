"""The rl-evidence document (infra/documents/rl-evidence.yaml, decision X1) against the live function's
own input rules, and its script against the read-only rule (Phase B2) and the lab nodes it runs on."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from gateway.functions import tool_input
from rl_common.evidence import PROFILES
from rl_common.redact import redact

DOCUMENT = Path(__file__).resolve().parents[2] / "infra" / "documents" / "rl-evidence.yaml"


@pytest.fixture(scope="module")
def document() -> dict:
    return yaml.safe_load(DOCUMENT.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def script(document) -> str:
    (step,) = document["mainSteps"]
    assert step["action"] == "aws:runShellScript"
    assert step["precondition"] == {"StringEquals": ["platformType", "Linux"]}
    (text,) = step["inputs"]["runCommand"]
    return text


def test_the_document_takes_exactly_profile_and_pod(document):
    assert document["schemaVersion"] == "2.2"
    assert set(document["parameters"]) == {"profile", "pod"}


def test_profile_is_one_of_the_five_profiles(document):
    profile = document["parameters"]["profile"]
    assert profile["type"] == "String" and "default" not in profile
    assert profile["allowedValues"] == list(PROFILES)


@pytest.mark.parametrize("pod", ["", "a", "orders-api-6f9c7d8b5-x2k9p", "x" * 63, "x" * 64, "Web-1", "a;b", "a b", "a'b", "a$(id)", "a\nb", "a_b"])
def test_pod_pattern_of_the_document_accepts_what_the_function_accepts_or_empty(document, pod):
    pattern = document["parameters"]["pod"]["allowedPattern"]
    assert document["parameters"]["pod"]["default"] == ""
    by_document = re.fullmatch(pattern, pod) is not None
    by_function = pod == "" or tool_input.POD.fullmatch(pod) is not None
    assert by_document == by_function, pod


def test_the_script_finishes_before_the_function_stops_polling(document):
    from gateway.functions.live import handler

    (step,) = document["mainSteps"]
    assert int(step["inputs"]["timeoutSeconds"]) < handler.POLL_SECONDS


def test_the_parameters_reach_the_script_only_once_each_inside_single_quotes(script):
    assert re.findall(r"\{\{\s*(\w+)\s*\}\}", script) == ["profile", "pod"]
    assert "profile='{{ profile }}'" in script and "pod='{{ pod }}'" in script


def test_the_script_has_a_branch_for_each_profile_and_no_other(script):
    branches = re.findall(r"^\s+([a-z0-9_]+)\)\s*$", script, flags=re.MULTILINE)
    assert branches == list(PROFILES)


def test_kubectl_only_reads(script):
    verbs = re.findall(r"(?:^|[\s;&|(])k (\w+)", script)
    assert verbs and set(verbs) <= {"get", "describe"}, verbs
    # kubectl itself is called only inside k(), on the one line that defines it.
    (definition,) = [line for line in script.splitlines() if line.startswith("k() {")]
    assert 'kubectl "$@"' in definition and "kubectl" not in script.replace(definition, "")


def test_systemctl_only_shows(script):
    assert set(re.findall(r"systemctl\s+(\S+)", script)) == {"show"}


def test_kubectl_is_never_asked_by_host_name(script):
    # k3s runs with its own node name on the lab nodes (project43-node), so the host name finds nothing.
    (line,) = [line.strip() for line in script.splitlines() if "${node}" in line]
    assert line == 'echo "profile ${profile} on ${node}"'


def test_one_pod_is_shown_without_the_list_that_would_push_it_out_of_the_cut(script):
    detail, rest = script.split('if [ -n "${pod}" ]; then')[1].split("else\n", 1)
    assert "k describe pod" in detail and rest.lstrip().startswith("k get pods --all-namespaces\n")


def test_df_leaves_out_the_mounts_of_the_containers(script):
    lines = [line.strip() for line in script.splitlines() if line.strip().startswith("df ")]
    assert len(lines) == 2 and all("-x overlay -x tmpfs" in line for line in lines)


def test_du_stops_before_the_document_times_out(document, script):
    # SSM returns no output of a command that timed out, so a slow du would lose df and lsof as well.
    (step,) = document["mainSteps"]
    (limit,) = re.findall(r"timeout (\d+) du ", script)
    assert script.count("du -") == 1 and int(limit) < int(step["inputs"]["timeoutSeconds"])
    # A stopped du keeps what it has printed, without the directory it was in: the agent has to know that.
    assert f'[ $? -eq 124 ]; then echo "du stopped after {limit} seconds: the sizes below are not complete"' in script


def test_backup_status_reads_the_backup_timer_and_ends_without_an_error(script):
    branch = script.split("backup_status)")[1].split(";;")[0].strip().splitlines()
    assert "rl-backup.timer" in branch[0] and "LoadState" in branch[0]  # not-found: this node has no backup
    assert "Description" in branch[0] and "TimersMonotonic" in branch[0]  # how often a backup is due
    assert branch[-1].strip().startswith("date ")  # the exit code: a missing file is not a failed command


def test_pod_detail_comes_from_describe_so_redaction_sees_each_env_name_with_its_value(script):
    assert "describe pod" in script
    assert not re.search(r"-o\s*(yaml|json)|--output", script)
    value = "not-a-real-" + "pass"
    # kubectl describe: name and value on one line, which redaction recognises ...
    assert value not in redact(f"      DB_PASSWORD:  {value}")[0]
    # ... -o yaml: two lines, which it does not. That is why the script never asks for yaml.
    assert value in redact(f"    - name: DB_PASSWORD\n      value: {value}")[0]


def test_the_branches_are_the_only_case_on_profile(script):
    assert script.count('case "${profile}" in') == 1


@pytest.mark.parametrize(
    "word",
    ["rm ", "kill", "reboot", "shutdown", "delete", "apply", "patch", "scale", "restart", "cordon", "drain",
     "exec", "curl", "wget", "tee ", "chmod", "chown", "mv ", "cp ", "dd ", "truncate", "sudo"],
)
def test_the_script_has_no_command_that_writes_or_reaches_out(script, word):
    assert word not in script


def test_the_script_writes_no_file(script):
    redirects = re.findall(r"\d?>\s*([^\s;]+)", script)
    assert set(redirects) <= {"/dev/null", "&1"}, redirects

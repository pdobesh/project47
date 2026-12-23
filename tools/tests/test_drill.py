"""tools/drill.py: the agent is called while the fault is there, the run is recorded, and the drill always gets to
its own recovery. The drill is a real child process that only writes a log and a file named `fault`; the AWS
session is a stand-in. No network, no profile, no WSL."""

import io
import json
import os
import re
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

import agentcore_client as ac
import build_runbook_map
import drill

RT_ID = "rl_agent-AbCdEfGhIj"
ACCOUNT = "111122223333"
UTC = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")

# The log lines of project43 and project44. The file `fault` is there from the inject to the cleanup.
FAKE_DRILL = '''
import json, sys, time
from pathlib import Path

PROJECT = "%s"
name, mode = sys.argv[1:3]
fault, first = Path("fault"), PROJECT == "project43"


def log(text):
    print("2026-12-23T09:00:00.123Z", text, flush=True)


log("run-1: node found as arn:aws:sts::111122223333:assumed-role/x, evidence before")
if mode == "refuses":
    log("error: already active: X; wait until it resolves")
    sys.exit(2)
log(f"{name} inject" if first else f"{name} inject (the backup timer is stopped)")
fault.write_text("")
log("injected at 2026-12-23T09:00:00.123Z; waiting for X" if first else "injected; watching for BackupTooOld for up to 1800 s")
if mode == "slow":
    time.sleep(1)
if mode == "quiet":
    log("timeout: only none fired" if first else "BackupTooOld did not fire in the window")
else:
    log("all expected alerts firing" if first else "BackupTooOld firing")
if mode != "no hold":
    sys.stdin.read()  # until the pipe is closed
log(f"{name} cleanup")
fault.unlink()
log("health after cleanup: " + ("None" if mode == "sick" else "true (leftovers: none)"))
if mode != "no record":
    times = "2026-12-23T08:59:58.900Z", "2026-12-23T09:06:10.001Z"
    record = {"t_inject": times[0], "alerts": {"X": {"firing": times[1]}}} if first else {"inject_at": times[0], "firing_at": times[1]}
    Path("results/run-1.json").write_text(json.dumps(record))
    log("results/run-1.json written")
'''


class World:
    """The AWS session: it is its own factory and all of its clients. `during` runs inside the call of the agent."""

    def __init__(self, during=lambda: None, body=None):
        self.during, self.body, self.payloads, self.sessions, self.stopped = during, body, [], [], []
        self.enabled = "true"

    def __call__(self, profile):
        self.profile = profile
        return self

    def client(self, name, region_name=None):
        return self

    def get_caller_identity(self):
        return {"Account": ACCOUNT}

    def get_parameter(self, Name):
        assert Name == "/rl/agent/enabled"
        if isinstance(self.enabled, Exception):
            raise self.enabled
        return {"Parameter": {"Value": self.enabled}}

    def invoke_agent_runtime(self, **kw):
        self.payloads.append(json.loads(kw["payload"]))
        self.sessions.append((kw["qualifier"], kw["runtimeSessionId"]))
        self.during()
        body = self.body or {
            "mode": "triage", "alert": self.payloads[-1]["alert"], "tool_calls": [],
            "triage": {"outcome": {"final": {"root_cause": "unknown", "action_class": "escalate"}}, "evidence_ids": []}}
        return {"response": io.BytesIO(json.dumps(body).encode()), "traceId": "Root=1-5759e988-bd862e3fe1be46a994272793"}

    def stop_runtime_session(self, **kw):
        self.stopped.append(kw["runtimeSessionId"])


class AwsError(Exception):
    response = {"Error": {"Code": "ThrottlingException"}}


class ReadTimeoutError(Exception):
    response = None  # as in botocore


class Bench:
    """A folder with the other repository and the results, and the tool with its stand-ins."""

    def __init__(self, tmp_path, node):
        self.repo, self.results = tmp_path / node, tmp_path / "results"
        (self.repo / "tools").mkdir(parents=True)
        (self.repo / "results").mkdir()
        (self.repo / "tools" / "drill.py").write_text(FAKE_DRILL % node, encoding="utf-8")
        self.fault = self.repo / "fault"
        self.ledger, self.started, self.lines = tmp_path / "sessions.jsonl", [], []

    def main(self, name, mode="", world=None, *more, pgrep=1, **stand_ins):
        def popen(command, **kwargs):
            self.started.append((command, kwargs))
            return subprocess.Popen([sys.executable, "tools/drill.py", name, mode], **kwargs)

        stand_ins = {"out": self.lines.append, "popen": popen, "sleep": lambda _: time.sleep(0.02),
                     "run": lambda *_, **__: SimpleNamespace(returncode=pgrep, stdout=b"", stderr=b"")} | stand_ins
        where = ["--alert", "NodeFilesystemAlmostFull"] if name == drill.FALSE_PAGE else ["--repo", str(self.repo)]
        return drill.main(["--with-agent", name, "--runtime-id", RT_ID, *where, *more], world or World(), self.results,
                          self.ledger, **stand_ins)

    @property
    def text(self):
        return "\n".join(self.lines)

    def files(self):
        """The one recorded run: file name -> its content."""
        folders = list((self.results / "agent").glob("*"))
        assert len(folders) <= 1
        return {path.name: json.loads(path.read_text(encoding="utf-8")) for folder in folders for path in folder.iterdir()}


@pytest.fixture
def bench(tmp_path):
    return Bench(tmp_path, "project43")


@pytest.mark.parametrize(("name", "node", "alert"), [
    ("disk-full", "project43", "NodeFilesystemAlmostFull"),
    ("oom-kill", "project43", "KubePodOOMKilled"),
    ("silent-stop", "project44", "DatabaseBackupStale"),
])
def test_the_agent_is_called_while_the_fault_is_there_and_the_run_is_recorded(tmp_path, name, node, alert):
    bench, there = Bench(tmp_path, node), []

    def look():
        time.sleep(0.5)  # a drill that was released too early would have recovered by now
        there.append(bench.fault.exists())

    world = World(during=look)
    assert bench.main(name, world=world) == 0
    assert there == [True] and not bench.fault.exists(), "called during the fault, and the fault is gone at the end"
    assert world.profile == "rl-operator" and world.payloads == [{"mode": "triage", "alert": alert}]
    assert [qualifier for qualifier, _ in world.sessions] == ["live"] and world.stopped == [world.sessions[0][1]]
    assert ac.ledger_open(bench.ledger) == []

    files = bench.files()
    assert sorted(files) == ["drill.json", "evidence.json", "meta.json", "proposal.json"]
    proposal_at = files["drill.json"].pop("proposal_at")
    assert UTC.fullmatch(proposal_at) and files["drill.json"] == {
        "scenario": name, "alert": alert, "node": node, "fault_started_at": "2026-12-23T08:59:58Z",
        "alert_fired_at": "2026-12-23T09:06:10Z", "trace_id": "5759e988bd862e3fe1be46a994272793"}
    assert ACCOUNT not in bench.text + json.dumps(files) and "assumed-role" not in json.dumps(files)


@pytest.mark.parametrize("name", drill.SCENARIOS)
def test_the_drill_is_started_in_its_repository_without_a_shell_and_apart_from_this_terminal(tmp_path, name):
    bench = Bench(tmp_path, drill.SCENARIOS[name].node)
    bench.main(name)
    [(command, kwargs)] = bench.started
    wsl = ["wsl.exe", "-d", "Ubuntu-24.04", "-e"] if os.name == "nt" else []
    assert command == [*wsl, "bash", "-lc", 'exec "$0" "$@"', *drill.SCENARIOS[name].command]
    assert kwargs["cwd"] == bench.repo and "shell" not in kwargs and kwargs["stdin"] == subprocess.PIPE
    assert kwargs["stdout"] != subprocess.PIPE, "a pipe that breaks would end the drill before its cleanup"
    assert kwargs.items() >= drill.DETACHED.items() and drill.DETACHED


def test_every_alert_the_agent_gets_has_a_runbook():
    assert set(drill.NODES) <= set(build_runbook_map.build()) and len(drill.NODES) == len(drill.SCENARIOS)


def fail_with(error):
    def during():
        raise error
    return during


@pytest.mark.parametrize(("world", "reason"), [
    (World(during=fail_with(AwsError())), "AWS error: ThrottlingException"),
    (World(during=fail_with(ReadTimeoutError(f"arn:aws:x::{ACCOUNT}:y"))), "ReadTimeoutError"),
    (World(during=fail_with(KeyboardInterrupt())), "KeyboardInterrupt"),
    (World(body=["no object"]), "the runtime answered something that is not a JSON object"),
    (World(body={"error": f"bad request of {ACCOUNT}"}), "no triage in the answer: bad request of "),
])
def test_a_failed_call_is_recorded_and_the_drill_recovers(bench, world, reason):
    assert bench.main("disk-full", world=world) == 1
    assert not bench.fault.exists() and world.stopped and "health after cleanup: true" in bench.text
    files = bench.files()
    assert list(files) == ["error.json"], "no drill.json: this is not a live run for tools/cost_report.py"
    assert files["error.json"]["error"].startswith(reason) and files["error.json"]["proposal_at"] is None
    assert files["error.json"]["alert_fired_at"] == "2026-12-23T09:06:10Z"
    assert ACCOUNT not in bench.text + json.dumps(files)


def test_a_recovery_that_began_before_the_answer_makes_the_run_not_count(bench):
    def until_the_fault_is_gone():
        deadline = time.monotonic() + 20
        while not (bench.repo / "results" / "run-1.json").exists() and time.monotonic() < deadline:
            time.sleep(0.02)

    assert bench.main("disk-full", "no hold", World(during=until_the_fault_is_gone)) == 1
    files = bench.files()
    assert sorted(files) == ["error.json", "evidence.json", "meta.json", "proposal.json"]
    assert "before the agent had answered" in files["error.json"]["error"] and files["error.json"]["proposal_at"]


@pytest.mark.parametrize("node", ["project43", "project44"])
def test_without_an_alert_the_agent_is_not_called_and_the_drill_recovers(tmp_path, node):
    bench, world = Bench(tmp_path, node), World()
    assert bench.main("disk-full" if node == "project43" else "silent-stop", "quiet", world) == 1
    assert world.payloads == [] and bench.files() == {} and not bench.fault.exists()
    assert "the agent was not called" in bench.text


def test_a_drill_that_refuses_to_start_is_no_run_and_no_warning(bench):
    world = World()
    assert bench.main("disk-full", "refuses", world) == 1
    assert world.payloads == [] and "already active" in bench.text and "WARNING" not in bench.text


def test_ctrl_c_before_the_alert_gives_up_the_agent_but_not_the_recovery(bench):
    presses, world = [KeyboardInterrupt(), KeyboardInterrupt()], World()

    def sleep(_):
        if presses:
            raise presses.pop()
        time.sleep(0.02)

    assert bench.main("disk-full", "slow", world, sleep=sleep) == 1
    assert world.payloads == [] and not bench.fault.exists() and "health after cleanup: true" in bench.text
    assert "interrupted" in bench.text and "has not ended yet" in bench.text


def test_a_crash_of_the_tool_still_lets_the_drill_recover_first(bench):
    def out(line):
        if "all expected alerts firing" in line:
            raise RuntimeError("the terminal is gone")

    with pytest.raises(RuntimeError):
        bench.main("disk-full", out=out)
    assert (bench.repo / "results" / "run-1.json").exists() and not bench.fault.exists()


def test_a_recovery_that_is_not_seen_is_a_warning_with_the_way_out(bench):
    assert bench.main("disk-full", "sick") == 3
    assert "WARNING" in bench.lines[-1] and "project43-rl-drill with Drill=disk-full and Step=cleanup" in bench.lines[-1]


def test_without_the_record_of_the_drill_the_times_are_those_of_its_log(bench):
    assert bench.main("disk-full", "no record") == 0
    row = bench.files()["drill.json"]
    assert UTC.fullmatch(row["fault_started_at"]) and row["fault_started_at"] <= row["alert_fired_at"] <= row["proposal_at"]


@pytest.mark.parametrize("text", ["{", "[]", "{}", '{"inject_at": "2026-12-23T09:00:00Z", "firing_at": null}',
                                  '{"t_inject": "yesterday", "alerts": {"X": {"firing": "2026-12-23T09:00:00Z"}}}',
                                  '{"t_inject": "2026-12-23T09:00:00Z", "alerts": {}}'])
def test_a_record_without_both_times_gives_none(tmp_path, text):
    (tmp_path / "r.json").write_text(text, encoding="utf-8")
    assert drill.exact_times(tmp_path / "r.json") == {}


def test_a_false_page_starts_no_drill_and_has_no_fault_time(bench):
    world = World()
    assert bench.main(drill.FALSE_PAGE, world=world) == 0
    row = bench.files()["drill.json"]
    assert bench.started == [] and world.payloads == [{"mode": "triage", "alert": "NodeFilesystemAlmostFull"}]
    assert row.pop("proposal_at") and row == {
        "scenario": "false-page", "alert": "NodeFilesystemAlmostFull", "node": "project43", "fault_started_at": None,
        "alert_fired_at": None, "trace_id": "5759e988bd862e3fe1be46a994272793"}


def not_allowed(*_, **__):
    raise AssertionError("a dry run starts nothing and calls nothing")


@pytest.mark.parametrize("name", [*drill.SCENARIOS, drill.FALSE_PAGE])
def test_a_dry_run_starts_nothing_and_calls_nothing(tmp_path, name):
    scenario = drill.SCENARIOS.get(name)
    bench = Bench(tmp_path, scenario.node if scenario else "project43")
    assert bench.main(name, "", not_allowed, "--dry-run", popen=not_allowed, run=not_allowed) == 0
    assert ("would start" in bench.text) == bool(scenario) and '"mode": "triage"' in bench.text
    assert not bench.results.exists() and not bench.ledger.exists()


def test_nothing_starts_while_a_drill_runs_or_when_that_cannot_be_seen(bench):
    def missing(*_, **__):
        raise FileNotFoundError("wsl.exe")

    assert bench.main("disk-full", pgrep=0) == 1 and "already running" in bench.lines[-1]
    assert bench.main("disk-full", pgrep=2) == 1 and "cannot look" in bench.lines[-1]
    assert bench.main("disk-full", run=missing) == 1 and "cannot look" in bench.lines[-1]
    assert bench.main(drill.FALSE_PAGE, pgrep=0) == 1, "a false page needs a healthy system"
    assert bench.started == [] and bench.files() == {}


def test_nothing_starts_while_the_agent_is_switched_off(bench):
    for enabled, reason in (("false", "switched off"), (AwsError(), "ThrottlingException")):
        world = World()
        world.enabled = enabled
        assert bench.main("disk-full", world=world) == 1 and reason in bench.lines[-1]
    assert bench.started == [] and bench.files() == {}


@pytest.mark.parametrize("line", ["disk-full cleanup", "stopped early: disk-full cleanup", "cleanup ran"])
def test_every_way_a_recovery_begins_is_seen(line):
    assert re.match(drill.STEPS["cleanup"], line)
    assert not re.match(drill.STEPS["cleanup"], "held 12 s before cleanup")


@pytest.mark.parametrize(("command", "found"), [
    ("python3 tools/drill.py run disk-full", True),
    ("python3 tools/drill.py --profile project43-rl-operator run oom-kill --hold", True),
    ("python3 tools/drill.py silent-stop --run 3", True),
    (f"python3 -B -c {drill.HOLD}", True),
    ("python3 tools/drill.py evidence cluster", False),
    ("/init python.exe C:/x/tools/drill.py --with-agent silent-stop --repo C:/x/project44", False),
])
def test_a_running_drill_is_told_from_this_tool(command, found):
    assert bool(re.search(drill.RUNNING, command)) is found


def test_the_wrong_repository_and_wrong_arguments_start_nothing(tmp_path, bench):
    assert bench.main("silent-stop") == 1 and "not the folder of project44" in bench.lines[-1]
    for argv in (["disk-full"], ["false-page"], ["disk-full", "--alert", "KubePodOOMKilled", "--repo", "x"],
                 ["false-page", "--alert", "KubePodOOMKilled", "--repo", "x"], ["false-page", "--alert", "disk-full"]):
        with pytest.raises(SystemExit) as stop:
            drill.main(["--with-agent", *argv, "--runtime-id", RT_ID], not_allowed)
        assert stop.value.code == 2
    assert bench.started == []


def test_the_hold_for_project44_is_valid_python():
    compile(drill.HOLD, "HOLD", "exec")


@pytest.mark.skipif(os.name == "nt", reason="the drills run on Linux: select cannot wait for a pipe on Windows")
@pytest.mark.parametrize("ending", ["released", "fails"])
def test_the_hold_for_project44_waits_after_the_first_verify(tmp_path, ending):
    """HOLD with a drill that has the same parts as project44's: main(argv, aws), the class Aws and log()."""
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools" / "drill.py").write_text('''
import time


def log(text):
    print(text, flush=True)


class Aws:
    def drill(self, instance, drill, step, before=None, timeout=660):
        log(step)
        return step


def main(argv=None, aws=None):
    assert argv == ["silent-stop"]
    aws.drill("i", "silent-stop", "inject")
    try:
        assert aws.drill("i", "silent-stop", "verify", timeout=5) == "verify"
    finally:
        aws.drill("i", "silent-stop", "cleanup")
    aws.drill("i", "silent-stop", "verify")
    return 7
''', encoding="utf-8")
    child = subprocess.Popen([sys.executable, *drill.SCENARIOS["silent-stop"].command[1:]], cwd=tmp_path, text=True,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    lines = [child.stdout.readline().strip() for _ in range(3)]
    assert lines[:2] == ["inject", "verify"] and "waits for the agent" in lines[2]
    time.sleep(0.5)
    assert child.poll() is None, "the fault is still there"
    if ending == "fails":
        child.send_signal(2)  # whatever ends the wait, the drill cleans up
    child.stdin.close()
    assert child.stdout.read().split()[0] == "cleanup"
    child.stdout.close()
    assert (child.wait(timeout=20) == 7) is (ending == "released")

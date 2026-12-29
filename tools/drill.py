#!/usr/bin/env python3
"""One live run of the agent on a real fault (PLAN.md B3, B4, step 14), or on a healthy system (B6).

    python tools/drill.py --with-agent disk-full --repo <folder of project43>     # or oom-kill
    python tools/drill.py --with-agent silent-stop --repo <folder of project44>   # about 17 minutes to the alert
    python tools/drill.py --with-agent false-page --alert <alert with a runbook>  # no drill, no fault

Owner only: the agent is called with the profile `rl-operator`, the drill uses the operator profile of its own
repository (D8). Its node has to be on, and no other node with the tag RlLiveTarget: the live tool answers no_target.
The agent must not be switched off. --dry-run prints what would be started and called, and does neither.

The drill runs as a child process and this tool reads its log. At the line that says the alert fires it calls
the agent (tools/triage.py) with the alert name of the runbook. Neither the name of the drill nor the name of
the alert in the other repository has a runbook here. The drill keeps the fault until this tool closes the pipe
to it, right after the answer. project43 can wait like that itself (--hold; its "press Enter" is not for you).
project44 cannot and would recover about 20 seconds after the alert, so HOLD runs its drill as it is and waits
after its last look at the fault.

The recovery is the drill's own, and nothing here can keep it from running. A failed call, Ctrl+C, a crash and a
closed terminal all close the pipe, and without that both waits end after 8 minutes. Ctrl+C does not reach the
drill; during the call it takes effect when the call ends, after 3 minutes at most. The log is a temporary file,
because a broken pipe would end the drill before its cleanup. It is deleted at the end, but not if this tool is
killed or its window closed.

results/agent/<run id>/ gets the files of agent/record.py (the model's responses included) and drill.json, which tools/cost_report.py
reads. Of the drill's own record only two times are taken. A run that does not count (no answer, or the recovery
began before it) gets error.json instead of drill.json: the same keys and the reason.

Exit codes: 0 recorded and recovered, 1 no run that counts, 2 wrong arguments, 3 the recovery was not seen: the
fault may still be on the node.
"""

from __future__ import annotations

import argparse
import functools
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agentcore_client as ac  # noqa: E402
import kill_switch  # noqa: E402
import triage  # noqa: E402
from agentcore_client import ToolError  # noqa: E402

RESULTS = ac.REPO / "results"
FALSE_PAGE = "false-page"
POLL_S = 0.5

# Uses what project44's own tests use: main(argv, aws) and the class Aws. The first `verify` is its last look at
# the fault, inside the `try` that cleans up whatever happens.
HOLD = """\
# tools/drill.py silent-stop, held while its alert fires
import select, sys
sys.path.insert(0, "tools")
import drill

class Aws(drill.Aws):
    held = False

    def drill(self, instance, name, step, *args, **kwargs):
        done = super().drill(instance, name, step, *args, **kwargs)
        if step == "verify" and not self.held:
            self.held = True
            drill.log("the recovery waits for the agent (at most 8 minutes)")
            select.select([sys.stdin], [], [], 480)
        return done

sys.exit(drill.main(["silent-stop"], Aws()))
"""


@dataclass(frozen=True)
class Scenario:
    node: str  # the repository of the drill, and its node
    alert: str  # the name the agent gets, from gateway/alert_rules.sample.yaml
    command: tuple[str, ...]


SCENARIOS = {
    "disk-full": Scenario("project43", "NodeFilesystemAlmostFull",
                          ("python3", "tools/drill.py", "run", "disk-full", "--hold")),
    "oom-kill": Scenario("project43", "KubePodOOMKilled", ("python3", "tools/drill.py", "run", "oom-kill", "--hold")),
    "silent-stop": Scenario("project44", "DatabaseBackupStale", ("python3", "-B", "-c", HOLD)),
}
NODES = {scenario.alert: scenario.node for scenario in SCENARIOS.values()}

# What a drill logs, in both repositories, after the time at the start of each line.
STEPS = {
    "inject": r"\S+ inject\b",  # from here on the fault may be on the node
    "injected": r"injected\b",
    "fires": r"(all expected alerts|BackupTooOld) firing",
    "quiet": r"timeout: only .* fired|BackupTooOld did not fire",
    "cleanup": r"(stopped early: )?(\S+ )?cleanup\b",
    "healthy": r"health after cleanup: [Tt]rue\b",
}
WRITTEN = re.compile(r"(results/[\w-]+\.json) written")
DRILL_TIME = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?Z")
# For pgrep: a drill that is running, started here or by hand. This tool is not one: `--with-agent` follows its name.
RUNNING = r"drill\.py( --(profile|region)[ =][^ ]+)* (run|silent-stop|restore-db)"
# A console or a session of its own, so Ctrl+C does not reach the drill. On Windows it would not reach this tool
# either while wsl.exe shares its console.
DETACHED: dict = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}


class Drill:
    """A drill while it runs: its log, and the pipe that holds its recovery back."""

    def __init__(self, child, log, node: str, out, sleep) -> None:
        self.child, self.log, self.node, self.out, self.sleep = child, log, node, out, sleep
        self.rest = b""
        self.seen: dict[str, str] = {}  # step -> when its line was first read
        self.record: str | None = None  # the drill's own record, once it has written it

    def read(self) -> None:
        """Show the new lines and note the steps in them."""
        from agent import record

        self.rest += self.log.read()
        while b"\n" in self.rest:
            raw, self.rest = self.rest.split(b"\n", 1)
            line = raw.decode("ascii", "backslashreplace").rstrip()
            message = line.partition(" ")[2]
            for step, pattern in STEPS.items():
                if re.match(pattern, message):
                    self.seen.setdefault(step, ac.utc_now())
            if written := WRITTEN.match(message):
                self.record = written[1]
            self.out(f"{self.node} | {record.masked(line)}")

    def until(self, *steps: str) -> None:
        """Read on until one of the steps is in the log or the drill has ended."""
        while True:
            ended = self.child.poll() is not None
            self.read()
            if ended or self.seen.keys() & set(steps):
                return
            self.sleep(POLL_S)

    def release(self) -> None:
        """Let the drill recover. A second call does nothing."""
        self.child.stdin.close()


def check_repo(repo: Path, node: str) -> None:
    tool = repo / "tools" / "drill.py"
    if not tool.is_file() or f'PROJECT = "{node}"' not in tool.read_text(encoding="utf-8"):
        raise ToolError(f"--repo is not the folder of {node} (on Windows as C:/..., not /mnt/c/...)")


def check_agent_is_on(session) -> None:
    """While the agent is switched off, every run ends as `agent_disabled`: the fault would be for nothing."""
    try:
        value = session.client("ssm", region_name=ac.REGION).get_parameter(Name=kill_switch.PARAMETER)["Parameter"]["Value"]
    except Exception as error:  # noqa: BLE001 - an AWS error is reported by its code, anything else is a bug
        code = ac.aws_error(error)
        if not code:
            raise
        raise ToolError(f"cannot read {kill_switch.PARAMETER}: {code}") from error
    if value != "true":
        raise ToolError("the agent is switched off (tools/agent_switch.py on)")


def check_no_drill_runs(linux: list[str], run) -> None:
    """One fault at a time (B4). Sees a drill started by this tool or by hand on this machine, also one that still
    recovers behind a closed terminal. The drill itself refuses while its own alert is active."""
    try:
        found = run([*linux, "pgrep", "-f", RUNNING], stdin=subprocess.DEVNULL, capture_output=True, **DETACHED)
    except OSError as error:
        raise ToolError(f"cannot look for a running drill: {type(error).__name__}") from error
    if found.returncode == 0:
        raise ToolError("a drill is already running: wait until it has recovered")
    if found.returncode != 1:  # wsl.exe writes its own errors in UTF-16
        text = (found.stdout + found.stderr).replace(b"\0", b"").decode("ascii", "backslashreplace")
        raise ToolError(f"cannot look for a running drill: {' '.join(text.split()) or found.returncode}")


def ask(client, arn: str, payload: dict, run_id: str, ledger: Path | None) -> tuple[ac.Answer | None, str | None]:
    """The answer of the agent, and the reason if it holds no triage. Raises nothing: a drill is waiting."""
    try:
        answer = triage.one_call(client, arn, payload, run_id, ledger=ledger)
    except ToolError as error:
        return None, str(error)
    except (Exception, KeyboardInterrupt) as error:  # noqa: BLE001 - its text could name the account
        code = ac.aws_error(error)
        return None, f"AWS error: {code}" if code else type(error).__name__
    return answer, (None if "triage" in answer else f"no triage in the answer: {answer.get('error')}")


def exact_times(path: Path) -> dict[str, str]:
    """Fault and alert time from the drill's own record. Its alert time is the one of Prometheus; the log shows the
    alert only at the next poll, every 10 or 30 seconds. Empty if there is no record or not both times in it."""
    try:
        drill = json.loads(path.read_text(encoding="utf-8"))
        if "alerts" in drill:  # project43
            times = drill["t_inject"], max(alert["firing"] for alert in drill["alerts"].values())
        else:
            times = drill["inject_at"], drill["firing_at"]
        fault, alert = (f"{DRILL_TIME.fullmatch(value)[1]}Z" for value in times)
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    return {"fault_started_at": fault, "alert_fired_at": alert}


def save(folder: Path, row: dict) -> None:
    from agent import record

    folder.mkdir(parents=True, exist_ok=True)
    text = json.dumps(record.masked(row), indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    (folder / ("error.json" if "error" in row else "drill.json")).write_text(text, encoding="utf-8", newline="\n")


def main(argv: list[str] | None = None, session_factory=ac.session_with_profile, results: Path = RESULTS,
         ledger: Path | None = None, out=functools.partial(print, flush=True), popen=subprocess.Popen,
         run=subprocess.run, sleep=time.sleep) -> int:
    top = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    top.add_argument("--with-agent", required=True, choices=[*SCENARIOS, FALSE_PAGE], help="the live run to do")
    top.add_argument("--repo", type=Path, help="folder of project43 or project44, where the drill is")
    top.add_argument("--alert", choices=list(NODES), help="only for false-page: the alert the agent is called for")
    top.add_argument("--runtime-id", help="rl_agent-<10 characters> (or RL_RUNTIME_ID)")
    top.add_argument("--profile", default=ac.DEFAULT_PROFILE, help=f"AWS profile (default {ac.DEFAULT_PROFILE})")
    top.add_argument("--wsl", default="Ubuntu-24.04", help="WSL distribution with the aws CLI (default Ubuntu-24.04)")
    top.add_argument("--dry-run", action="store_true", help="print what would be started and called")
    args = top.parse_args(argv)
    name, scenario = args.with_agent, SCENARIOS.get(args.with_agent)
    if (args.repo is None) != (scenario is None) or (args.alert is None) == (scenario is None):
        top.error("a drill needs --repo, and false-page needs --alert instead")

    alert = scenario.alert if scenario else args.alert
    node, payload = NODES[alert], {"mode": "triage", "alert": alert}
    linux = ["wsl.exe", "-d", args.wsl, "-e"] if os.name == "nt" else []
    # A login shell, because the aws CLI is on the PATH of a login shell only.
    command = [*linux, "bash", "-lc", 'exec "$0" "$@"', *scenario.command] if scenario else []
    try:
        rt_id = ac.runtime_id(args.runtime_id)
        if scenario:
            check_repo(args.repo, node)
        if args.dry_run:
            if scenario:
                out(f"would start in {args.repo}: {shlex.join(command)}")
            out(f"would call the agent as {args.profile} {'when the alert fires' if scenario else 'at once'}: "
                f"{json.dumps(payload)}")
            out("would write results/agent/<run id>/")
            return 0
        session = session_factory(args.profile)
        arn = ac.runtime_arn(session, rt_id)
        check_agent_is_on(session)
        check_no_drill_runs(linux, run)
    except ToolError as error:
        out(f"error: {error}. Nothing was started.")
        return 1
    client = session.client("bedrock-agentcore", region_name=ac.REGION)

    def live_run(drill: Drill | None = None) -> tuple[Path, dict]:
        """Call the agent, let the drill recover and record the run. All before the drill has ended: the answer is
        paid for, and the owner may close the window."""
        from agent import record

        run_id = ac.new_run_id(name)
        folder = results / "agent" / run_id
        out(f"calling the agent for {alert}, this may take 3 minutes")
        answer, error = ask(client, arn, payload, run_id, ledger)
        # The time of the proposal includes the stop of the session, which one_call does before it returns.
        row = {"scenario": name, "alert": alert, "node": node, "fault_started_at": None, "alert_fired_at": None,
               "proposal_at": None if error else ac.utc_now(), "trace_id": None if answer is None else answer.trace_id}
        if drill:
            drill.read()
            if not error and "cleanup" in drill.seen:
                error = "the drill began its recovery before the agent had answered"
            drill.release()
            row |= {"fault_started_at": drill.seen.get("injected"), "alert_fired_at": drill.seen.get("fires")}
        if answer is not None and "triage" in answer:
            record.write(answer, results / "agent", run_id)
            final = record.masked(answer["triage"]["outcome"].get("final"))
            out(json.dumps({"final": final, **triage.summary(answer)}, sort_keys=True))
        if error:
            row["error"] = error
            out(f"this run does not count: {record.masked(error)}")
        save(folder, row)
        out(f"recorded in results/agent/{run_id}")
        return folder, row

    if not scenario:
        return 1 if "error" in live_run()[1] else 0

    folder, row = None, {}
    with tempfile.TemporaryDirectory(prefix="rl-drill-", ignore_cleanup_errors=True) as temp:
        path = Path(temp) / "log"
        # Leaving this block for whatever reason closes the pipe and waits for the drill.
        with path.open("wb") as sink, path.open("rb") as log, popen(
                command, cwd=args.repo, stdin=subprocess.PIPE, stdout=sink, stderr=subprocess.STDOUT,
                **DETACHED) as child:
            drill = Drill(child, log, node, out, sleep)
            try:
                drill.until("fires", "quiet")
                if "fires" in drill.seen:
                    folder, row = live_run(drill)
            except KeyboardInterrupt:
                out("interrupted: the agent is not called, the drill goes on to its own recovery")
            finally:
                drill.release()
            while True:
                try:
                    drill.until()
                    break
                except KeyboardInterrupt:
                    out("the drill has not ended yet: leave this window open to see its recovery")

    if folder and drill.record:
        save(folder, row | exact_times(args.repo / drill.record))
    if "inject" in drill.seen and "healthy" not in drill.seen:
        out(f"WARNING: the recovery was not seen, the fault may still be on the node of {node}. Clean up by hand: "
            f"document {node}-rl-drill with Drill={name} and Step=cleanup (README of {node}, \"By hand\")")
        return 3
    if not folder:
        out("the agent was not called: no run is recorded")
    return 0 if folder and "error" not in row else 1


if __name__ == "__main__":
    sys.exit(main())

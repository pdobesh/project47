"""Check the run records of Brief 7 and write its two README sections from them (PLAN.md, B7 and section 9).

    python tools/cost_report.py               print "Agent, live" and "Cost of Brief 7"
    python tools/cost_report.py --readme      check, then write them into README.md, between the two markers
    python tools/cost_report.py --validate    check the records and the session ledger instead

It reads files of this repository only: no AWS call, no model call. Claude may run it too.

A run is a folder under results/agent/ with the files of agent/record.py. With a drill.json (written by
tools/drill.py) it is a live run; without one it is a test call, which is not in the table but in the
cost. A live run that the kill switch refused (violation `agent_disabled`) is no triage: it stays in the
records and in the cost, the README names it under the table, and it does not count. results/agent/v1/ holds the archived evaluation report of Brief 5, so it is not a run.

--validate, and --readme before it writes, asks of each run: are its files there, is its session in the
ledger, does drill.json keep its contract, and does agent.answer.finalize give the recorded answer again
(schema 2, evidence IDs returned in that run, policy)? An answer the agent refused has to be an
escalation with a reason code. And every session of results/agent/sessions.jsonl has to be stopped. A
problem line names fields, counts and IDs, never a text of an answer.

--validate alone also asks for what PLAN.md, section 9 wants of the whole set: at least two live runs of
each drill, and for each of these a trace ID and the model's responses. A live run that recorded no trace ID
gets it from tools/fill_trace_ids.py. --readme does not ask for this, so it can write a part of the runs.

Expected root cause: no file here defines one per scenario. The recorded cases define one per alert
(cases/case_map.yaml, cases/<case>/expected.json), so a drill is compared with the one fault its alert
has there, and a run on a healthy system with `none`. Without exactly one answer there is no verdict.

The cost comes from the records and list prices, not from the bill. Tokens are measured; the rest is an
upper bound with the assumptions of PLAN.md, section 8. The date is the last one in the ledger, never
today, so a second run gives the same bytes.

Exit codes: 0 all right, 1 a problem (one line each, and nothing is written).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import ROUND_DOWN, ROUND_UP, Decimal
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agent import answer, corpus, limits, pricing, record  # noqa: E402
from rl_common import policy  # noqa: E402

START = "<!-- cost_report:start (written by tools/cost_report.py, do not edit by hand) -->"
END = "<!-- cost_report:end -->"
PLAIN = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
RUN_TIME = re.compile(r"[0-9]{8}T[0-9]{6}Z(?=-)")

# The contract with tools/drill.py.
DRILL = "drill.json"
DRILL_KEYS = {"scenario", "alert", "node", "fault_started_at", "alert_fired_at", "proposal_at", "trace_id"}
FAULTS = ("disk-full", "oom-kill", "silent-stop")  # the drills of PLAN.md, step 14
HEALTHY = "false-page"  # a run on a healthy system: no fault and no alert time
# Beside DRILL_KEYS, only in a record that tools/fill_trace_ids.py has filled.
SOURCE_KEY, FILLED_LATER = "trace_id_source", "aws/spans, filled later by tools/fill_trace_ids.py"
TRACE = re.compile(r"[0-9a-f]{32}")
RUNS_PER_FAULT = 2  # PLAN.md, step 14
SWITCHED_OFF = "agent_disabled"  # the violation of a run that the kill switch refused (agent/limits.py)

# USD in eu-north-1, AWS Price List API, publication 2026-11-30 (PLAN.md, section 0). For the Runtime the
# dearer pair "v2", as in the estimate of section 8. The price of the model is in agent/pricing.json.
AGENTCORE_PRICES = "2026-11-30"
VCPU_HOUR = Decimal("0.1276")
GB_HOUR = Decimal("0.0169")
GATEWAY_CALL = Decimal("0.000005")
# Assumptions of the cost model (PLAN.md of 2026-12-22, section 8).
TRIAGE_MODEL_MAX = Decimal("0.003")  # USD for one triage: at most 40 000 tokens, almost all input
GATEWAY_CALLS = 8  # at most, for one triage
CPU_SECONDS, MEMORY_SECONDS = 90, 390  # a run; a run and the idle timeout of 300 s, if the stop call fails
SESSION_MAX = (CPU_SECONDS * VCPU_HOUR + MEMORY_SECONDS * GB_HOUR) / 3600  # 1 vCPU and 1 GB
NODE_HOUR, NODE_HOURS = Decimal("0.12"), 4  # about, in USD; about, in hours

COLUMNS = ("Run", "Scenario", "Root cause", "As expected", "Action", "Reason code", "Alert to proposal", "Turns",
           "Tool calls", "Tokens", "Release")
LEGEND = ("As expected: is the final root cause the one that the recorded cases with the same alert expect "
          "(`cases/*/expected.json`), or `none` on a healthy system? This repository defines no expected cause "
          "per scenario. Reason code: why the code, not the model, ended a run as an escalation. Its root cause "
          "is then `unknown`, which counts as no.")


@dataclass(frozen=True)
class Run:
    """One folder under results/agent/. `drill` is None for a test call."""

    run_id: str
    evidence: dict
    proposal: dict
    meta: dict
    drill: dict | None
    responses: bool = False  # responses/turn<k>.json: at least turn 1, each a JSON object


@dataclass(frozen=True)
class Session:
    """One session of the ledger. `stopped` is None as long as it has no `stopped` line."""

    session_id: str
    run_id: str
    mode: str
    started: str
    stopped: str | None = None


@dataclass(frozen=True)
class Records:
    """All that the tool reads. `problems`: what could not be read or used, one line each."""

    runs: list[Run]
    sessions: list[Session]
    rollbacks: dict[str, dict]
    killswitches: dict[str, dict]
    problems: list[str]


def when(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")


def seconds(start: str, end: str) -> int:
    return int((when(end) - when(start)).total_seconds())


# Reading the records


def read_json(path: Path, problems: list[str]) -> dict | None:
    """The JSON object in a file, or None and a line in `problems`."""
    name = f"{path.parent.name}/{path.name}"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        problems.append(f"{name}: missing")
    except ValueError:
        problems.append(f"{name}: not JSON")
    else:
        if isinstance(data, dict):
            return data
        problems.append(f"{name}: not a JSON object")
    return None


def read_runs(root: Path, problems: list[str]) -> list[Run]:
    """The runs in order of their IDs. A folder that holds no file of a run is not one."""
    runs = []
    for folder in sorted(root.glob("*"), key=lambda path: path.name):
        names = (*record.FILES, DRILL) if (folder / DRILL).exists() else record.FILES
        if not any((folder / name).exists() for name in names):
            continue
        files = {name: read_json(folder / name, problems) for name in names}
        if None in files.values():
            continue
        turns = [read_json(path, problems) for path in sorted(folder.glob("responses/turn*.json"))]
        responses = (folder / "responses" / "turn1.json").is_file() and None not in turns
        run = Run(folder.name, files["evidence.json"], files["proposal.json"], files["meta.json"], files.get(DRILL),
                  responses)
        if run.drill is not None and (problem := drill_problem(run.drill, run.evidence.get("alert"))):
            problems.append(f"{run.run_id}/{DRILL}: {problem}")
        if run.meta.get("model_id") != pricing.load()["model_id"]:
            problems.append(f"{run.run_id}: agent/pricing.json has no price for its model")
        runs.append(run)
    return runs


def drill_problem(drill: dict, alert: object) -> str | None:
    """What breaks the contract with tools/drill.py. `alert`: the one the agent got."""
    keys = set(drill) - {SOURCE_KEY}
    if keys != DRILL_KEYS:
        return f"missing or unknown keys: {', '.join(sorted(keys ^ DRILL_KEYS))}"
    if drill["alert"] != alert:
        return "its alert is not the one the agent got"
    times = [drill["fault_started_at"], drill["alert_fired_at"], drill["proposal_at"]]
    if drill["scenario"] == HEALTHY:
        if times[:2] != [None, None]:
            return f"{HEALTHY} with a fault time or an alert time"
        del times[:2]
    try:
        return None if sorted(times, key=when) == times else "the times are not in the order fault, alert, proposal"
    except (TypeError, ValueError):
        return "a time is missing or not like 2026-12-23T09:00:00Z"


def read_ledger(path: Path, problems: list[str]) -> list[Session]:
    """Every session in order of its start (agentcore_client.ledger_open gives only the open ones)."""
    sessions: dict[str, Session] = {}
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
            key, at = entry["session_id"], entry["at"]
            when(at)
            if entry["event"] == "started":
                sessions[key] = Session(key, entry["run_id"], entry["mode"], at)
            elif entry["event"] == "stopped":
                sessions[key] = replace(sessions[key], stopped=at)
        except (KeyError, TypeError, ValueError):
            problems.append(f"{path.name}: line {number} is not an event of a started session")
    if not sessions:
        problems.append(f"{path.name}: missing or empty, so nothing shows that the sessions are stopped")
    return list(sessions.values())


def load(results: Path) -> Records:
    problems: list[str] = []
    runs = read_runs(results / "agent", problems)
    sessions = read_ledger(results / "agent" / "sessions.jsonl", problems)
    measured = {}
    for kind in ("rollback", "killswitch"):
        files = {path.name: read_json(path, problems) for path in sorted((results / kind).glob("*.json"))}
        measured[kind] = {name: data for name, data in files.items() if data is not None}
    return Records(runs, sessions, measured["rollback"], measured["killswitch"], problems)


# --validate


def refused(run: Run) -> bool:
    """A live run that the kill switch refused: the agent did not triage, so it is no observation."""
    return run.drill is not None and run.proposal.get("violation") == SWITCHED_OFF


def answer_problem(run: Run) -> str | None:
    """Why the final answer is neither the one the agent's own check gives nor an escalation with a reason."""
    recorded = tuple(run.proposal.get(key) for key in ("final", "violation", "proposal"))
    final, violation, proposal = recorded
    if proposal is None:  # no answer, or one the agent refused before the policy
        if final == policy.ESCALATE and violation in limits.REASONS:
            return None
        return "no checked proposal, and the final answer is not an escalation with a known reason code"
    returned, alert = run.evidence.get("evidence_ids") or [], run.evidence.get("alert")
    again = answer.finalize(run.proposal.get("raw_proposal"), returned, alert)
    if again.proposal is None:
        # After its first colon the detail quotes the answer. Masking can lengthen a summary past its limit.
        return f"the answer fails the check of the agent: {again.violation}, {again.detail.split(': ')[0]}"
    if (again.final, again.violation, again.proposal) != recorded:
        return "the recorded answer is not the one the check of the agent gives for the raw proposal"
    return None


def validate(records: Records) -> list[str]:
    """Every problem of the records, one line each."""
    problems = list(records.problems)
    in_ledger = {session.run_id for session in records.sessions}
    for run in records.runs:
        if problem := answer_problem(run):
            problems.append(f"{run.run_id}: {problem}")
        if in_ledger and run.run_id not in in_ledger:
            problems.append(f"{run.run_id}: its session is not in sessions.jsonl")
    problems += [f"sessions.jsonl: {s.session_id} is not stopped" for s in records.sessions if s.stopped is None]
    return problems


def incomplete(records: Records) -> list[str]:
    """What is still missing for PLAN.md, section 9, check 2, one line each. Runs on a healthy system and
    other drills are not among its six."""
    drills = [run for run in records.runs if run.drill and run.drill.get("scenario") in FAULTS and not refused(run)]
    counts = Counter(run.drill["scenario"] for run in drills)
    problems = [f"live runs: {counts[fault]} of {fault}, {RUNS_PER_FAULT} are needed"
                for fault in FAULTS if counts[fault] < RUNS_PER_FAULT]
    for run in drills:
        if not TRACE.fullmatch(str(run.drill.get("trace_id"))):
            problems.append(f"{run.run_id}/{DRILL}: no trace_id of 32 hex digits")
        if not run.responses:
            problems.append(f"{run.run_id}: no responses/turn<k>.json of the model")
    return problems


# The section "Agent, live"


def cell(value: object) -> str:
    """A value of a record as the report shows it: a plain name or number, "-" for null, never free text."""
    if value is None:
        return "-"
    return str(value) if PLAIN.fullmatch(str(value)) else "?"


def digits(value: int) -> str:
    return f"{value:,}".replace(",", " ")


def many(count: int, noun: str) -> str:
    return f"{digits(count)} {noun}{'' if count == 1 else 's'}"


def table(columns: tuple[str, ...], rows: list[list[str]]) -> list[str]:
    return ["| " + " | ".join(row) + " |" for row in (columns, ["---"] * len(columns), *rows)]


def run_link(run: Run) -> str:
    """The folder of a run, named by its time: the rest of the ID repeats the alert."""
    time = RUN_TIME.match(run.run_id)
    return f"[{time[0] if time else run.run_id}](results/agent/{run.run_id})"


def usage_of(run: Run) -> dict | None:
    """The tokens of a run. None for null and for 0: a run that ended in an error records one of them,
    whatever its earlier model calls used."""
    usage = run.meta.get("usage") or {}
    return usage if usage.get("total") else None


def expected_cause(drill: dict, cases: Path) -> str | None:
    """The root cause this repository expects of a live run, or None if it does not give exactly one."""
    if drill["scenario"] == HEALTHY:
        return "none"  # schema 2: nothing is wrong
    if drill["scenario"] not in FAULTS:
        return None  # another drill can raise the same alert for another cause
    same_alert = [entry.case for entry in corpus.load_case_map(cases).values() if entry.alert == drill["alert"]]
    expected = [json.loads((cases / case / "expected.json").read_text(encoding="utf-8")) for case in same_alert]
    causes = {case["root_cause"] for case in expected} - {"none"}  # not a false alarm: a fault was started
    return causes.pop() if len(causes) == 1 else None


def live_row(run: Run, expected: str | None) -> list[str]:
    drill, meta, final, usage = run.drill, run.meta, run.proposal.get("final") or {}, usage_of(run)
    cause = final.get("root_cause")
    verdict = "-" if expected is None else "yes" if cause == expected else f"no (expected {expected})"
    fired, calls = drill["alert_fired_at"], cell(meta.get("tool_calls"))
    if meta.get("malformed_tool_calls"):
        calls += f" ({cell(meta['malformed_tool_calls'])} malformed)"
    return [
        run_link(run), cell(drill["scenario"]), cell(cause), verdict, cell(final.get("action_class")),
        cell(run.proposal.get("violation")), f"{seconds(fired, drill['proposal_at'])} s" if fired else "-",
        cell(meta.get("turns")), calls, digits(usage["total"]) if usage else "-", cell(meta.get("release")),
    ]


def footer(live: list[Run]) -> str:
    """The footer the brief asks for, from the runs that exist."""
    runs = Counter(cell(run.drill["scenario"]) for run in live)
    if len(set(runs.values())) == 1:
        n = f"n = {min(runs.values())} per scenario,"
    else:
        n = f"n per scenario: {', '.join(f'{name} {count}' for name, count in runs.items())};"
    models = sorted({f"`{cell(run.meta.get('model_id'))}` in `{cell(run.meta.get('region'))}`" for run in live})
    return f"{n} observations, not rates. Model: {', '.join(models)}."


def rollback_lines(measured: dict[str, dict]) -> list[str]:
    return [
        f"- Rollback from version {cell(data.get('from_version'))} to {cell(data.get('to_version'))}: "
        f"{cell(data.get('rollback_seconds'))} s from the start of the apply to the first answer of the old version, "
        f"{cell(data.get('merge_to_old_version_seconds'))} s from the merge ([record](results/rollback/{name}))."
        for name, data in measured.items()
    ] or ["- Rollback time: not measured yet."]


def killswitch_lines(measured: dict[str, dict]) -> list[str]:
    lines = []
    for name, data in measured.items():
        took = data.get("off_confirmed_to_refusal_seconds")
        text = f"no run was refused in {many(len(data.get('runs') or []), 'run')}"
        if took is not None:
            text = (f"{cell(took)} s from the confirmed `off` to the end of the first refused run; "
                    "the resolution is one run plus up to 10 s of cache")
        lines.append(f"- Kill switch: {text} ([record](results/killswitch/{name})).")
    return lines or ["- Kill switch time: not measured yet."]


def live_section(records: Records, cases: Path) -> list[str]:
    live = [run for run in records.runs if run.drill and not refused(run)]
    off = [f"{run_link(run)} ({cell(run.drill['scenario'])})" for run in records.runs if refused(run)]
    tests = [run_link(run) for run in records.runs if not run.drill]
    lines = ["## Agent, live", ""]
    if live:
        expected = [expected_cause(run.drill, cases) for run in live]
        lines += [*table(COLUMNS, list(map(live_row, live, expected))), "", footer(live), "", LEGEND]
        if None in expected:
            lines[-1] += " No verdict (`-`): this repository does not give exactly one expected root cause."
    else:
        lines.append("No live run is recorded yet.")
    if off:
        lines += ["", f"Not counted, and not in the table: {', '.join(off)}. The agent switch was off "
                  f"(`{SWITCHED_OFF}`), so the agent did not triage. The cost below counts it."]
    if tests:
        lines += ["", f"Test calls are left out here, but the cost below counts them: {', '.join(tests)}."]
    return [*lines, "", *rollback_lines(records.rollbacks), *killswitch_lines(records.killswitches)]


# The section "Cost of Brief 7"


def usd(amount: Decimal) -> Decimal:
    """Rounded up, so that a bound stays one."""
    return amount.quantize(Decimal("0.0001"), ROUND_UP)


def session_cost(session: Session) -> Decimal:
    """At most: 1 vCPU and 1 GB from start to stop, never more than the worst case of the plan. One second
    is added because the ledger cuts both times to whole seconds."""
    if session.stopped is None:
        return SESSION_MAX
    return min((seconds(session.started, session.stopped) + 1) * (VCPU_HOUR + GB_HOUR) / 3600, SESSION_MAX)


def cost_rows(records: Records) -> list[tuple[str, str, str, Decimal]]:
    """Item, basis, kind and USD. The ledger says how many triages there were: a run of the kill switch
    test leaves a session there and no folder."""
    sessions = records.sessions
    usage = {run.run_id: tokens for run in records.runs if (tokens := usage_of(run))}
    tokens_in, tokens_out = (sum(tokens[kind] for tokens in usage.values()) for kind in ("input", "output"))
    triages = [session.run_id for session in sessions if session.mode == "triage"]
    unrecorded = len(triages) - len(usage.keys() & set(triages))
    at_gateway = sum(session.mode != "info" for session in sessions)
    rows = [
        ("Model", f"{many(len(usage), 'run')} with {digits(tokens_in)} input and {digits(tokens_out)} output tokens",
         "measured", usd(pricing.cost_usd(pricing.load(), tokens_in, tokens_out))),
        ("Model, tokens not recorded", f"{many(unrecorded, 'run')}, {TRIAGE_MODEL_MAX} USD each",
         "bound", usd(unrecorded * TRIAGE_MODEL_MAX)),
        ("Runtime", f"{many(len(sessions), 'session')} from start to stop, 1 vCPU and 1 GB",
         "bound", usd(sum(map(session_cost, sessions), Decimal(0)))),
        ("Gateway", f"{many(at_gateway, 'session')}, {GATEWAY_CALLS} calls each",
         "bound", usd(at_gateway * GATEWAY_CALLS * GATEWAY_CALL)),
    ]
    return [*rows, ("Total", "without the node", "at most", sum(row[3] for row in rows))]


def node_line(runs: list[Run]) -> str:
    """The lab node, apart from the total. The records show a part of its time; the plan estimates all of it."""
    drills = [run.drill for run in runs if run.drill and run.drill["fault_started_at"]]
    on_node = sum(seconds(drill["fault_started_at"], drill["proposal_at"]) for drill in drills)
    text = f"Listed apart, the lab node: about {NODE_HOUR} USD per hour. "
    if on_node:
        cost = (on_node * NODE_HOUR / 3600).quantize(Decimal("0.01"), ROUND_DOWN)
        text += f"The live runs used at least {many(on_node // 60, 'minute')}, from fault to proposal: {cost} USD. "
    return text + f"The plan estimates about {NODE_HOURS} hours: {NODE_HOURS * NODE_HOUR} USD."


def cost_section(records: Records) -> list[str]:
    prices = pricing.load()
    last = max(session.stopped or session.started for session in records.sessions)
    return [
        "## Cost of Brief 7",
        "",
        f"As of {last[:10]}, from the run records and the session ledger, not from the bill. List prices of "
        f"`{prices['region']}`, published {prices['source']['publication_date'][:10]} (model) and {AGENTCORE_PRICES} "
        "(AgentCore). Amounts in the table are rounded up.",
        "",
        *table(("Item", "Basis", "Kind", "USD"), [[*row[:3], str(row[3])] for row in cost_rows(records)]),
        "",
        f"The bounds rest on the assumptions of PLAN.md, section 8: at most {TRIAGE_MODEL_MAX} USD for the model and "
        f"{GATEWAY_CALLS} gateway calls in one triage, and at most 1 vCPU for {CPU_SECONDS} s and 1 GB for "
        f"{MEMORY_SECONDS} s in one session, at the dearer of the two list prices (V2). By the same section "
        "CloudWatch, S3 and GitHub Actions cost about 0. "
        "Runs of the agent outside the Runtime (local, evaluation) are not counted.",
        "",
        node_line(records.runs),
    ]


def fill(page: bytes, text: str) -> bytes | None:
    """The page with `text` between the markers and every other byte as it was. None if the markers are not
    there once each, in order."""
    start, end = START.encode(), END.encode()
    if page.count(start) != 1 or page.count(end) != 1 or page.index(end) < page.index(start):
        return None
    before, after = page[:page.index(start)], page[page.index(end):]
    # The rule at the end: what follows the markers in README.md is not part of the cost section.
    return before + start + f"\n\n{text}\n\n---\n\n".encode() + after


def main(argv: list[str] | None = None, results: Path = REPO / "results", cases: Path = corpus.CASES_DIR,
         readme: Path = REPO / "README.md", out=print) -> int:
    top = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = top.add_mutually_exclusive_group()
    mode.add_argument("--validate", action="store_true", help="check the records and the session ledger instead")
    mode.add_argument("--readme", action="store_true", help="write the sections into README.md between the markers")
    args = top.parse_args(argv)
    records = load(results)
    problems = validate(records) if args.validate or args.readme else records.problems
    if args.validate:
        problems += incomplete(records)
    for problem in problems:
        out(problem)
    if problems:
        return 1
    if args.validate:
        live = len([run for run in records.runs if run.drill and not refused(run)])
        off = len([run for run in records.runs if refused(run)])
        not_counted = f"{many(off, 'refused run')} not counted, " if off else ""
        out(f"ok: {many(live, 'live run')}, {not_counted}{many(len(records.runs) - live - off, 'test call')}, "
            f"{many(len(records.sessions), 'session')}, all stopped")
        return 0
    text = "\n".join([*live_section(records, cases), "", *cost_section(records)])
    if not args.readme:
        out(text)
        return 0
    page = readme.read_bytes()
    filled = fill(page, text)
    if filled is None:
        out(f"{readme.name}: needs `{START}` and then `{END}`, once each")
        return 1
    readme.write_bytes(filled)
    out(f"{readme.name}: {'no change' if filled == page else 'written'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

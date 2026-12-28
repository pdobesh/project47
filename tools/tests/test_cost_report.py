"""Tests of tools/cost_report.py on records made here: the check, the table of the live runs, the cost and the
README. agent/record.py writes the runs and agent/answer.py decides them, so a change of either shows here."""

import json
from decimal import Decimal
from types import SimpleNamespace

import pytest

import agentcore_client as ac
import cost_report
import rollback_test
from agent import answer, record

EVIDENCE = "ab" * 32
SUMMARY = "text-of-the-answer"  # in every answer, in no output
ALERTS = {"disk-full": "NodeFilesystemAlmostFull", "oom-kill": "KubePodOOMKilled", "silent-stop": "DatabaseBackupStale"}
DISK = ("disk_full_deleted_open", "runbook_step")


def raw(cause, action, **changes):
    """What the model fills in."""
    return {"root_cause": cause, "confidence": 0.9, "evidence_ids": [EVIDENCE], "action_class": action,
            "runbook_step": None, "revert_commit": None, "summary": SUMMARY, **changes}


def change(path, **changes):
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), **changes}), encoding="utf-8")


class Lab:
    """A results folder and a README. Each run starts one hour after the one before and takes 20 seconds."""

    def __init__(self, root):
        self.agent, self.readme, self.hour = root / "results" / "agent", root / "README.md", 8
        self.agent.mkdir(parents=True)
        self.results, self.ledger = self.agent.parent, self.agent / "sessions.jsonl"
        self.readme.write_bytes(f"# Title \u2014\r\n\n{cost_report.START}\n{cost_report.END}\n\nafter".encode())

    def session(self, run_id, mode="triage", started="2026-12-23T08:00:00Z", stopped="2026-12-23T08:00:20Z"):
        line = {"session_id": f"rl-triage-{run_id}-0123", "run_id": run_id, "mode": mode, "endpoint": "live"}
        ac.ledger_add({**line, "event": "started", "at": started}, self.ledger)
        if stopped:
            ac.ledger_add({"event": "stopped", "session_id": line["session_id"], "at": stopped}, self.ledger)

    def run(self, scenario, given, tokens=(9000, 300), **triage):
        """A live run, or a test call for scenario None. `given`: the raw answer, or a reason code for none."""
        self.hour += 1
        day, alert = f"2026-12-23T{self.hour:02}", ALERTS.get(scenario, "NodeFilesystemAlmostFull")
        outcome = answer.escalate(given) if isinstance(given, str) else answer.finalize(given, [EVIDENCE], alert)
        run_id = f"20261223T{self.hour:02}0610Z-{alert}"
        folder = record.write({
            "mode": "triage", "alert": alert, "release": "2026.12.23-1", "prompt_hash": "c" * 64,
            "model_id": "amazon.nova-lite-v1:0", "region": "eu-north-1", "tool_calls": [],
            "responses": [{"stopReason": "end_turn"}],
            "triage": {"outcome": outcome.as_dict(), "reason": outcome.violation, "stop_reason": "end_turn",
                       "turns": 4, "tool_calls": 3, "malformed_tool_calls": 0, "evidence_ids": [EVIDENCE],
                       "input_tokens": tokens[0], "output_tokens": tokens[1], "total_tokens": sum(tokens), **triage},
        }, self.agent, run_id)
        if scenario:
            fault = scenario != "false-page"
            drill = {"scenario": scenario, "alert": alert, "node": "project43", "trace_id": "0f" * 16,
                     "fault_started_at": f"{day}:00:00Z" if fault else None,
                     "alert_fired_at": f"{day}:06:10Z" if fault else None, "proposal_at": f"{day}:06:30Z"}
            (folder / "drill.json").write_text(json.dumps(drill), encoding="utf-8")
        self.session(run_id, started=f"{day}:06:10Z", stopped=f"{day}:06:30Z")
        return folder

    def six_runs(self):
        self.run("disk-full", raw(*DISK, runbook_step="release_deleted_open_files"), tokens=(9120, 310))
        self.run("disk-full", raw(*DISK), tokens=(14800, 420), malformed_tool_calls=1)
        self.run("oom-kill", raw("oom_kill", "propose_pr"), tokens=(8700, 290))
        self.run("oom-kill", raw("oom_kill", "propose_pr", confidence=0.4), tokens=(10050, 350))
        self.run("silent-stop", raw("backup_stale", "runbook_step"), tokens=(7900, 260))
        self.run("silent-stop", raw("none", "no_action"), tokens=(7750, 240))

    def tool(self, *argv):
        lines = []
        code = cost_report.main(list(argv), results=self.results, readme=self.readme, out=lines.append)
        return code, "\n".join(lines)

    def check(self):
        """--validate without the lines about the runs that are still missing."""
        code, text = self.tool("--validate")
        rest = [line for line in text.splitlines() if not line.startswith("live runs: ")]
        return (1 if rest else 0), "\n".join(rest)

    def rows(self, first="Run"):
        """The table whose first column has this name, as one dict per row."""
        code, text = self.tool()
        assert code == 0, text
        block = next(part for part in text.split("\n\n") if part.startswith(f"| {first} |"))
        head, _, *rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in block.splitlines()]
        return [dict(zip(head, row, strict=True)) for row in rows]


@pytest.fixture
def lab(tmp_path):
    return Lab(tmp_path)


# --validate


def test_six_live_runs_and_a_test_call_pass_the_check(lab):
    lab.six_runs()
    lab.run(None, "gateway_error")
    assert lab.tool("--validate") == (0, "ok: 6 live runs, 1 test call, 7 sessions, all stopped")


@pytest.mark.parametrize("given", [raw(*DISK, evidence_ids=["cd" * 32]), raw(*DISK, summary=SUMMARY * 60),
                                   raw("oom_kill", "runbook_step"), "limit_turns"])
def test_an_answer_that_the_agent_refused_is_an_escalation_and_no_problem(lab, given):
    lab.run("disk-full", given)
    assert lab.check()[0] == 0
    assert (lab.rows()[0]["Root cause"], lab.rows()[0]["Action"]) == ("unknown", "escalate")


ESCALATE = {"root_cause": "unknown", "action_class": "escalate"}
FAILS = "the answer fails the check of the agent: "
NOT_AN_ESCALATION = "no checked proposal, and the final answer is not an escalation with a known reason code"


@pytest.mark.parametrize(("file", "changes", "problem"), [
    ("proposal.json", {"final": {"root_cause": "none", "action_class": "no_action"}},
     "the recorded answer is not the one the check of the agent gives for the raw proposal"),
    ("proposal.json", {"raw_proposal": raw(*DISK, summary=SUMMARY * 60)}, FAILS + "schema, summary"),
    ("proposal.json", {"proposal": None}, NOT_AN_ESCALATION),
    ("proposal.json", {"proposal": None, "final": ESCALATE, "violation": "tired"}, NOT_AN_ESCALATION),
    ("evidence.json", {"evidence_ids": []},
     FAILS + f"evidence_id, 1 evidence ID(s) never returned in this run, first {EVIDENCE}"),
])
def test_a_wrong_answer_is_one_line_without_its_text(lab, file, changes, problem):
    folder = lab.run("disk-full", raw(*DISK))
    change(folder / file, **changes)
    assert lab.check() == (1, f"{folder.name}: {problem}")


@pytest.mark.parametrize(("changes", "problem"), [
    ({"note": "x"}, "missing or unknown keys: note"),
    ({"alert": "KubePodOOMKilled"}, "its alert is not the one the agent got"),
    ({"alert_fired_at": None}, "a time is missing or not like 2026-12-23T09:00:00Z"),
    ({"proposal_at": "2026-12-23T09:00:01Z"}, "the times are not in the order fault, alert, proposal"),
    ({"scenario": "false-page"}, "false-page with a fault time or an alert time"),
])
def test_a_drill_file_outside_its_contract_stops_the_check_and_the_report(lab, changes, problem):
    folder = lab.run("disk-full", raw(*DISK))
    change(folder / "drill.json", **changes)
    assert lab.check() == (1, f"{folder.name}/drill.json: {problem}")
    for argv in ([], ["--readme"]):
        assert lab.tool(*argv) == (1, f"{folder.name}/drill.json: {problem}")


def test_files_that_are_missing_or_broken_are_named_and_nothing_is_written(lab):
    folder, before = lab.run("disk-full", raw(*DISK)), lab.readme.read_bytes()
    (folder / "meta.json").unlink()
    (folder / "proposal.json").write_text("{", encoding="utf-8")
    (folder / "drill.json").write_text("[]", encoding="utf-8")
    problems = ("proposal.json: not JSON", "meta.json: missing", "drill.json: not a JSON object")
    lines = "\n".join(f"{folder.name}/{problem}" for problem in problems)
    assert lab.check() == (1, lines)
    for argv in ([], ["--readme"]):
        assert lab.tool(*argv) == (1, lines)
    assert lab.readme.read_bytes() == before


def test_every_session_has_to_be_stopped_and_every_run_needs_one(lab):
    folder = lab.run("disk-full", raw(*DISK))
    lab.ledger.unlink()
    assert lab.check() == (
        1, "sessions.jsonl: missing or empty, so nothing shows that the sessions are stopped")
    lab.session("other", stopped=None)
    assert lab.check() == (1, f"{folder.name}: its session is not in sessions.jsonl\n"
                                         "sessions.jsonl: rl-triage-other-0123 is not stopped")
    assert [entry["run_id"] for entry in ac.ledger_open(lab.ledger)] == ["other"]  # what stop_sessions.py stops
    ac.ledger_add({"event": "stopped", "session_id": "never started", "at": "2026-12-23T08:00:20Z"}, lab.ledger)
    assert "sessions.jsonl: line 2 is not an event of a started session" in lab.check()[1]


def test_a_model_without_a_price_is_a_problem(lab):
    folder = lab.run(None, raw(*DISK))
    change(folder / "meta.json", model_id="another-model")
    assert lab.tool() == (1, f"{folder.name}: agent/pricing.json has no price for its model")


# --validate, the whole set (PLAN.md, section 9, check 2)


def test_partial_data_fails_the_check_and_is_still_written_into_the_readme(lab):
    assert lab.tool("--readme")[0] == 1  # no ledger at all
    lab.run("disk-full", raw(*DISK))
    assert lab.tool("--validate") == (1, "live runs: 1 of disk-full, 2 are needed\n"
                                         "live runs: 0 of oom-kill, 2 are needed\n"
                                         "live runs: 0 of silent-stop, 2 are needed")
    assert lab.tool("--readme") == (0, "README.md: written")


def test_test_calls_and_false_pages_are_not_among_the_six(lab):
    lab.run(None, "gateway_error")
    lab.run("false-page", raw("none", "no_action", evidence_ids=[]))
    code, text = lab.tool("--validate")
    assert code == 1 and text.count("live runs: 0 of ") == 3


def test_a_run_refused_by_the_kill_switch_is_named_but_is_not_one_of_the_six(lab):
    lab.six_runs()
    folder = lab.run("silent-stop", "agent_disabled")
    change(folder / "drill.json", trace_id=None)
    assert lab.tool("--validate") == (0, "ok: 6 live runs, 1 refused run not counted, 0 test calls, "
                                         "7 sessions, all stopped")
    assert len(lab.rows()) == 6
    text = lab.tool()[1]
    assert "n = 2 per scenario," in text
    assert f"(results/agent/{folder.name}) (silent-stop). The agent switch was off (`agent_disabled`)" in text


def test_a_refused_run_does_not_fill_a_missing_one(lab):
    lab.run("silent-stop", raw("none", "no_action"))
    lab.run("silent-stop", "agent_disabled")
    assert "live runs: 1 of silent-stop, 2 are needed" in lab.tool("--validate")[1]


@pytest.mark.parametrize("trace", [None, "", "1-5759e988-bd862e3fe1be46a994272793", "0F" * 16])
def test_each_of_the_six_needs_a_trace_id_and_the_responses(lab, trace):
    lab.six_runs()
    first, second = sorted(path.parent for path in lab.agent.glob("*/drill.json"))[:2]
    change(first / "drill.json", trace_id=trace)
    (second / "responses" / "turn1.json").unlink()
    assert lab.tool("--validate") == (1, f"{first.name}/drill.json: no trace_id of 32 hex digits\n"
                                         f"{second.name}: no responses/turn<k>.json of the model")
    assert lab.tool("--readme")[0] == 0


# Agent, live


def test_the_table_has_one_row_per_live_run_and_the_footer_of_the_brief(lab):
    lab.six_runs()
    rows = lab.rows()
    columns = ("Scenario", "Root cause", "As expected", "Action", "Reason code")
    assert [tuple(row[column] for column in columns) for row in rows] == [
        ("disk-full", "disk_full_deleted_open", "yes", "runbook_step", "-"),
        ("disk-full", "disk_full_deleted_open", "yes", "runbook_step", "-"),
        ("oom-kill", "oom_kill", "yes", "propose_pr", "-"),
        ("oom-kill", "unknown", "no (expected oom_kill)", "escalate", "low_confidence"),
        ("silent-stop", "backup_stale", "yes", "runbook_step", "-"),
        ("silent-stop", "none", "no (expected backup_stale)", "no_action", "-"),
    ]
    assert {column: value for column, value in rows[1].items() if column not in columns} == {
        "Run": "[20261223T100610Z](results/agent/20261223T100610Z-NodeFilesystemAlmostFull)",
        "Alert to proposal": "20 s", "Turns": "4", "Tool calls": "3 (1 malformed)", "Tokens": "15 220",
        "Release": "2026.12.23-1"}
    footer = "\nn = 2 per scenario, observations, not rates. Model: `amazon.nova-lite-v1:0` in `eu-north-1`.\n"
    assert footer in lab.tool()[1]


def test_a_false_page_expects_none_and_the_footer_counts_what_is_there(lab):
    lab.six_runs()
    lab.run("false-page", raw("none", "no_action", evidence_ids=[]))
    assert (lab.rows()[-1]["As expected"], lab.rows()[-1]["Alert to proposal"]) == ("yes", "-")
    footer = "\nn per scenario: disk-full 2, oom-kill 2, silent-stop 2, false-page 1; observations, not rates."
    assert footer in lab.tool()[1]


def test_the_expected_cause_is_the_one_fault_of_the_recorded_cases_with_the_same_alert(tmp_path):
    def expected(scenario, alert, cases=cost_report.corpus.CASES_DIR):
        return cost_report.expected_cause({"scenario": scenario, "alert": alert}, cases)

    assert [expected(*item) for item in ALERTS.items()] == ["disk_full_deleted_open", "oom_kill", "backup_stale"]
    assert expected("false-page", "KubePodOOMKilled") == "none"
    assert expected("disk-full-visible", "NodeFilesystemAlmostFull") is None  # not a drill of the plan
    assert expected("disk-full", "NoSuchAlert") is None
    for case, cause in (("a", "oom_kill"), ("b", "backup_stale")):
        (tmp_path / case).mkdir()
        (tmp_path / case / "expected.json").write_text(json.dumps({"root_cause": cause}), encoding="utf-8")
    two_faults = "c001: {case: a, alert: Two}\nc002: {case: b, alert: Two}\n"
    (tmp_path / "case_map.yaml").write_text(two_faults, encoding="utf-8")
    assert expected("disk-full", "Two", tmp_path) is None


def test_a_run_without_an_expected_cause_shows_its_cause_and_no_verdict(lab):
    lab.run("disk-full-visible", raw("unknown", "escalate"))
    assert (lab.rows()[0]["Root cause"], lab.rows()[0]["As expected"]) == ("unknown", "-")
    assert "No verdict (`-`): this repository does not give exactly one expected root cause." in lab.tool()[1]


def test_test_calls_are_named_but_not_in_the_table_and_other_folders_are_no_runs(lab):
    lab.run(None, "gateway_error")
    (lab.agent / "v1").mkdir()
    (lab.agent / "v1" / "2026-12-15.json").write_text("{}", encoding="utf-8")
    code, text = lab.tool()
    assert code == 0 and "No live run is recorded yet." in text and "v1" not in text
    link = "[20261223T090610Z](results/agent/20261223T090610Z-NodeFilesystemAlmostFull)"
    assert f"Test calls are left out here, but the cost below counts them: {link}." in text


def test_the_rollback_and_the_kill_switch_time_come_from_their_records(lab):
    lab.run(None, "gateway_error")
    assert "- Rollback time: not measured yet.\n- Kill switch time: not measured yet." in lab.tool()[1]
    rollback = rollback_test.build_record(
        SimpleNamespace(from_version="4", to_version="3", pr=1), {"merged_at": "2026-12-23T14:00:00Z"},
        {"run_id": "1", "approved_at": "2026-12-23T14:04:20Z", "apply_started_at": "2026-12-23T14:04:31Z"},
        {"first_old_version_at": "2026-12-23T14:05:12Z", "previous_answer_at": "2026-12-23T14:05:05Z", "probes": 9,
         "failed_probes": 0})
    for path, data in {
        "rollback/20261223T140000Z.json": rollback,
        "killswitch/20261223T120000Z.json": {"runs": [{}, {}], "off_confirmed_to_refusal_seconds": 14},
        "killswitch/20261223T130000Z.json": {"runs": [{}, {}], "first_refused_run": None},
    }.items():
        (lab.results / path).parent.mkdir(exist_ok=True)
        (lab.results / path).write_text(json.dumps(data), encoding="utf-8")
    text = lab.tool()[1]
    assert ("- Rollback from version 4 to 3: 41 s from the start of the apply to the first answer of the old version, "
            "312 s from the merge ([record](results/rollback/20261223T140000Z.json)).") in text
    assert "- Kill switch: 14 s from the confirmed `off` to the end of the first refused run;" in text
    assert "- Kill switch: no run was refused in 2 runs ([record](results/killswitch/20261223T130000Z.json))." in text


# Cost of Brief 7


def test_recorded_tokens_are_measured_and_everything_else_is_a_bound(lab):
    lab.run("disk-full", raw(*DISK), tokens=(9000, 300))
    lab.run(None, "model_error", tokens=(0, 0))  # an error records 0, whatever the calls before it used
    lab.session("killswitch-1")  # leaves no folder
    lab.session("info", mode="info")
    assert [tuple(row.values()) for row in lab.rows("Item")] == [
        ("Model", "1 run with 9 000 input and 300 output tokens", "measured", "0.0007"),  # 0.000585 + 0.000078
        ("Model, tokens not recorded", "2 runs, 0.003 USD each", "bound", "0.0060"),
        ("Runtime", "4 sessions from start to stop, 1 vCPU and 1 GB", "bound", "0.0034"),  # 4 x 21 s x 0.1445 / 3600
        ("Gateway", "3 sessions, 8 calls each", "bound", "0.0002"),  # 0.00012
        ("Total", "without the node", "at most", "0.0103"),
    ]
    # 6.5 minutes from the fault to the proposal are 0.013 USD.
    assert "The live runs used at least 6 minutes, from fault to proposal: 0.01 USD." in lab.tool()[1]


def test_no_session_costs_more_than_the_worst_case_of_the_plan():
    def cost(stopped):
        return cost_report.session_cost(cost_report.Session("s", "r", "triage", "2026-12-23T08:00:00Z", stopped))

    assert cost("2026-12-23T08:00:20Z") == 21 * Decimal("0.1445") / 3600
    assert cost(None) == cost("2026-12-23T18:00:00Z") == cost_report.SESSION_MAX
    assert round(cost_report.SESSION_MAX, 3) == Decimal("0.005")  # PLAN.md, section 8


def test_the_date_is_the_last_one_in_the_ledger(lab):
    lab.run(None, "gateway_error")
    assert "As of 2026-12-23, from the run records and the session ledger, not from the bill." in lab.tool()[1]
    lab.session("later", started="2026-12-24T23:59:50Z", stopped="2026-12-25T00:00:02Z")
    assert "As of 2026-12-25," in lab.tool()[1]


# README.md


def test_the_readme_gets_the_sections_between_the_markers_and_the_same_bytes_again(lab):
    lab.six_runs()
    before = lab.readme.read_bytes()
    assert lab.tool("--readme") == (0, "README.md: written")
    first = lab.readme.read_bytes()
    assert lab.tool()[1].encode() in first
    start, end = cost_report.START.encode(), cost_report.END.encode()
    assert first.startswith(before[:before.index(start)] + start) and first.endswith(before[before.index(end):])
    assert lab.tool("--readme") == (0, "README.md: no change")
    assert lab.readme.read_bytes() == first


def test_the_readme_is_written_from_checked_records_only(lab):
    lab.run("disk-full", raw(*DISK))
    lab.session("other", stopped=None)
    before = lab.readme.read_bytes()
    assert lab.tool()[0] == 0  # a look at the sections needs no check
    assert lab.tool("--readme") == (1, "sessions.jsonl: rl-triage-other-0123 is not stopped")
    assert lab.readme.read_bytes() == before


@pytest.mark.parametrize("page", ["", "{start}", "{end}{start}", "{start}{end}{end}", "{start}{start}{end}"])
def test_a_readme_without_one_pair_of_markers_is_not_touched(lab, page):
    lab.run(None, "gateway_error")
    page = page.format(start=cost_report.START, end=cost_report.END).encode()
    lab.readme.write_bytes(page)
    code, text = lab.tool("--readme")
    assert (code, text.split(":")[0], lab.readme.read_bytes()) == (1, "README.md", page)


def test_the_readme_of_this_repository_has_the_markers():
    assert cost_report.fill((cost_report.REPO / "README.md").read_bytes(), "") is not None


def test_no_output_holds_a_text_of_an_answer(lab):
    lab.six_runs()
    folder = lab.run("disk-full", raw(*DISK, summary=SUMMARY * 60))
    change(folder / "meta.json", release=SUMMARY + " and more")
    outputs = [lab.tool(*argv)[1] for argv in ([], ["--validate"], ["--readme"])]
    assert SUMMARY in (folder / "proposal.json").read_text(encoding="utf-8")
    assert not [text for text in (*outputs, lab.readme.read_text(encoding="utf-8")) if SUMMARY in text]
    assert lab.rows()[-1]["Release"] == "?"

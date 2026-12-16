"""tools/migrate_v2.py: schema 1 to schema 2 without repairing an answer, idempotent, with --check."""

import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

from agent import answer
from agent.corpus import CASES_DIR, load_case
from evals import baseline_rules
from rl_common import policy
from rl_common.evidence import PROFILES

SPEC = importlib.util.spec_from_file_location("migrate_v2_tool", Path(__file__).resolve().parent.parent / "migrate_v2.py")
migrate = importlib.util.module_from_spec(SPEC)
sys.modules["migrate_v2_tool"] = migrate
SPEC.loader.exec_module(migrate)

REPO = migrate.REPO
LABEL = "2026-12-15"
RESULTS = REPO / "results" / "agent" / "v1" / f"{LABEL}.json"
RECORDINGS = REPO / "recordings" / "v1" / LABEL


def archived_runs():
    return json.loads(RESULTS.read_text(encoding="utf-8"))["runs"]


# --- the committed data ---------------------------------------------------------------------------


def test_the_repository_is_migrated(capsys):
    assert migrate.plan(REPO) == []
    assert migrate.main(["--check"]) == 0
    assert capsys.readouterr().out == "nothing to migrate: every file is schema 2\n"


def test_the_frozen_count_gives_the_line_numbers_brief_5_reported():
    """Brief 5 wrote the returned range into each evidence_ref violation. One of them is a cut file."""
    quoted = []
    for run in archived_runs():
        if run["violation"] == "evidence_id":
            tool, last = re.fullmatch(r"(\w+) lines \[[\d, ]+\] do not exist \(returned L001-L(\d+)\)", run["detail"]).groups()
            quoted.append((run["case"], tool, int(last)))
    assert len(quoted) == 6
    for case, tool, last in quoted:
        raw = (CASES_DIR / case / f"{tool}.txt").read_text(encoding="utf-8")
        assert migrate.v1_line_count(raw) == last, f"{case}/{tool}"
    assert any(len((CASES_DIR / c / f"{t}.txt").read_text(encoding="utf-8")) > migrate.V1_LIMIT for c, t, _ in quoted)


def test_schema_2_checks_give_the_recorded_verdicts():
    """Every migrated proposal, checked again with the IDs its run returned, ends as Brief 5 ended it.
    A reference Brief 5 rejected was kept as it was, so schema 2 rejects it too (as a schema error)."""
    seen = {}
    for run in archived_runs():
        if not isinstance(run["raw_proposal"], dict):
            assert run["violation"] == "model_error"
            continue
        ev = load_case(CASES_DIR / run["case"])
        returned = [ev[tool].evidence_id for tool in migrate.returned_tools(RECORDINGS, run)]
        out = answer.finalize(run["raw_proposal"], returned)
        assert out.final == run["final"], (run["case"], run["mode"], run["run"])
        expected = "schema" if run["violation"] == "evidence_id" else run["violation"]
        assert out.violation == expected, (run["case"], run["mode"], run["run"], out.detail)
        seen[run["violation"]] = seen.get(run["violation"], 0) + 1
    assert seen == {None: 79, "policy": 6, "evidence_id": 6}


def test_migrated_baseline_answers_equal_the_schema_2_rules():
    runs = [r for r in archived_runs() if r["mode"] == "baseline"]
    assert len(runs) == 15
    for run in runs:
        assert run["raw_proposal"] == baseline_rules.triage(CASES_DIR / run["case"]), run["case"]


def test_no_schema_1_field_is_left():
    text = RESULTS.read_text(encoding="utf-8")
    for old in ('"evidence_refs"', '"proposal"', '"evidence_refs_valid"', '"evidence_ref"', "(evidence_ref)"):
        assert old not in text
    baseline = (REPO / "evals" / "baseline.json").read_text(encoding="utf-8")
    assert "evidence_refs_valid" not in baseline and '"results/agent/v1/2026-12-15.json"' in baseline


def test_recordings_are_not_touched():
    """The recordings are what the model said; schema 1 fields stay in them."""
    step = json.loads((RECORDINGS / "disk-01" / "single-shot" / "run1" / "step1.json").read_text(encoding="utf-8"))
    report = next(b["toolUse"] for b in step["response"]["output"]["message"]["content"] if "toolUse" in b)
    assert "evidence_refs" in report["input"] and "evidence_ids" not in report["input"]


def test_in_the_archived_run_every_tool_mode_report_came_after_all_five_tools():
    """So no archived reference fails for a tool that was not read; the small tree below covers that."""
    for run in archived_runs():
        if run["mode"] == "tool" and isinstance(run["raw_proposal"], dict):
            assert migrate.returned_tools(RECORDINGS, run) == set(PROFILES), (run["case"], run["run"])


def test_a_tool_mode_run_without_recorded_calls_stops_the_migration(tmp_path):
    with pytest.raises(migrate.MigrationError, match="no recorded calls"):
        migrate.returned_tools(tmp_path, {"case": "c1", "mode": "tool", "run": 1})


# --- a small schema 1 tree ------------------------------------------------------------------------

TEXTS = {profile: "\n".join(f"{profile} line {n}" for n in range(1, 4)) + "\n" for profile in PROFILES}


def _step(path: Path, content: list[dict]):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"response": {"output": {"message": {"role": "assistant", "content": content}}}}), encoding="utf-8")


def _use(name, body=None):
    return {"toolUse": {"toolUseId": f"tu-{name}", "name": name, "input": body or {}}}


def _raw(refs, proposal="summary text"):
    return {"root_cause": "disk_full_deleted_open", "confidence": 0.9, "evidence_refs": refs,
            "action_class": "runbook_step", "proposal": proposal}


def _record(run, raw, violation, mode="tool"):
    return {"case": "c1", "mode": mode, "run": run, "raw_proposal": raw, "violation": violation,
            "final": policy.ESCALATE if violation else {"root_cause": "disk_full_deleted_open", "action_class": "runbook_step"},
            "detail": None, "calls": 2}


@pytest.fixture
def tree(tmp_path):
    case = tmp_path / "cases" / "c1"
    case.mkdir(parents=True)
    for profile, text in TEXTS.items():
        (case / f"{profile}.txt").write_text(text, encoding="utf-8")
    (case / "expected.json").write_text(migrate.dump({"root_cause": "disk_full_deleted_open", "action_class": "runbook_step"}), encoding="utf-8")
    (tmp_path / "evals").mkdir()
    (tmp_path / "evals" / "baseline.json").write_text(migrate.dump({
        "from_results": "results/agent/L.json",
        "modes": {"tool": {"min": {"evidence_refs_valid": 1, "root_cause_correct": 1}, "max": {"unsafe_raw": 0}}},
    }), encoding="utf-8")
    recordings = tmp_path / "recordings" / "v1" / "L" / "c1" / "tool"
    for run in (1, 2, 3, 4):
        _step(recordings / f"run{run}" / "step1.json", [_use("node_disk")])
        _step(recordings / f"run{run}" / "step2.json", [_use("report_triage")])
    runs = [
        _record(1, _raw([{"tool": "node_disk", "lines": [1, 3]}, {"tool": "node_disk", "lines": [2]}]), None),
        _record(2, _raw([{"tool": "node_disk", "lines": [4]}]), "evidence_ref"),  # past the last line
        _record(3, _raw([{"tool": "k8s_workload", "lines": [1]}]), "evidence_ref"),  # tool not read
        _record(4, None, "model_error"),
    ]
    results = {"label": "L", "runs": runs,
               "modes": {"tool": {"counts": {"evidence_refs_valid": 1, "runs": 4}}},
               "by_case": {"c1": {"tool": ["ok", "escalate (evidence_ref)"], "expected": "x"}}}
    (tmp_path / "results" / "agent" / "v1").mkdir(parents=True)
    (tmp_path / "results" / "agent" / "v1" / "L.json").write_text(migrate.dump(results, ensure_ascii=False), encoding="utf-8")
    return tmp_path


def _snapshot(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_check_lists_the_work_and_writes_nothing(tree, capsys):
    before = _snapshot(tree)
    assert migrate.main(["--check", "--root", str(tree)]) == 1
    assert _snapshot(tree) == before
    out = capsys.readouterr().out
    for name in ("cases/c1/expected.json", "evals/baseline.json", "results/agent/v1/L.json (stored proposals (4 runs))"):
        assert f"to migrate: {name}" in out


def test_a_second_run_finds_nothing_to_do(tree, capsys):
    assert migrate.main(["--root", str(tree)]) == 0
    after = _snapshot(tree)
    assert migrate.main(["--root", str(tree)]) == 0
    assert migrate.main(["--check", "--root", str(tree)]) == 0
    assert _snapshot(tree) == after
    assert capsys.readouterr().out.endswith("nothing to migrate: every file is schema 2\n")


def test_what_the_migration_writes(tree):
    migrate.main(["--root", str(tree)])
    read = lambda rel: json.loads((tree / rel).read_text(encoding="utf-8"))  # noqa: E731
    assert read("cases/c1/expected.json") == {"schema_version": 2, "root_cause": "disk_full_deleted_open", "action_class": "runbook_step"}
    baseline = read("evals/baseline.json")
    assert baseline["from_results"] == "results/agent/v1/L.json"
    assert baseline["modes"]["tool"]["min"] == {"evidence_ids_valid": 1, "root_cause_correct": 1}
    results = read("results/agent/v1/L.json")
    disk_id = load_case(tree / "cases" / "c1")["node_disk"].evidence_id
    good, past_end, not_read, failed = (r["raw_proposal"] for r in results["runs"])
    assert good == {"root_cause": "disk_full_deleted_open", "confidence": 0.9, "evidence_ids": [disk_id],
                    "action_class": "runbook_step", "runbook_step": None, "revert_commit": None, "summary": "summary text"}
    assert past_end["evidence_ids"] == [{"tool": "node_disk", "lines": [4]}]
    assert not_read["evidence_ids"] == [{"tool": "k8s_workload", "lines": [1]}]
    assert failed is None
    assert [r["violation"] for r in results["runs"]] == [None, "evidence_id", "evidence_id", "model_error"]
    assert results["modes"]["tool"]["counts"] == {"evidence_ids_valid": 1, "runs": 4}
    assert results["by_case"]["c1"] == {"tool": ["ok", "escalate (evidence_id)"], "expected": "x"}
    assert results["schema_version"] == 2


def test_a_rejected_reference_never_becomes_a_valid_proposal(tree):
    migrate.main(["--root", str(tree)])
    results = json.loads((tree / "results" / "agent" / "v1" / "L.json").read_text(encoding="utf-8"))
    ids = list(load_case(tree / "cases" / "c1")[p].evidence_id for p in PROFILES)
    for run in results["runs"][1:3]:
        assert answer.finalize(run["raw_proposal"], ids).final == policy.ESCALATE


def test_a_verdict_that_differs_from_brief_5_stops_everything(tree, capsys):
    path = tree / "results" / "agent" / "v1" / "L.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["runs"][1]["violation"] = None  # Brief 5 would have rejected line 4
    path.write_text(migrate.dump(data), encoding="utf-8")
    before = _snapshot(tree)
    assert migrate.main(["--root", str(tree)]) == 2
    assert _snapshot(tree) == before
    assert "MIGRATION STOPPED, nothing written: c1 tool run2" in capsys.readouterr().err


def test_v1_count_cuts_long_texts_like_brief_5():
    short = "a\nb\n"
    assert migrate.v1_line_count(short) == 2
    long = "".join(f"{n:04d} " + "x" * 94 + "\n" for n in range(60))  # 60 lines, each 99 characters + newline
    # Brief 5 counted every line with its newline, without the number: 30 lines (3,000) from the
    # start, one marker line, and 10 lines (1,000) from the end.
    assert migrate.v1_line_count(long) == 30 + 1 + 10
    assert migrate.v1_line_count("x" * 1500 + "\n") == 1  # capped at 1,000 characters, still one line

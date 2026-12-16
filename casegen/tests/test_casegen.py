"""The synthetic corpus: committed files match the specs, and the composition is what PLAN.md says."""

import json
from collections import Counter
from pathlib import Path

import pytest

from casegen.build import CASES_DIR, EXPECTED_ACTION, build_all, load_specs
from agent.corpus import load_case
from rl_common.evidence import PROFILES

SPECS = load_specs()
EXAMPLE_KEY_ID = "AKIAIOSFODNN7EXAMPLE"


def _read_json(case_id: str, name: str) -> dict:
    return json.loads((CASES_DIR / case_id / name).read_text(encoding="utf-8"))


def test_committed_files_match_the_specs():
    for path, text in build_all(SPECS).items():
        assert path.exists(), f"missing {path}; run python -m casegen.build"
        assert path.read_text(encoding="utf-8") == text, f"{path} is out of date; run python -m casegen.build"


def test_every_case_directory_has_a_spec_and_seven_files():
    dirs = sorted(p.name for p in CASES_DIR.iterdir() if p.is_dir())
    assert dirs == sorted(SPECS)
    for case_id in dirs:
        names = sorted(p.name for p in (CASES_DIR / case_id).iterdir())
        assert names == sorted([f"{p}.txt" for p in PROFILES] + ["expected.json", "meta.json"])


def test_composition_matches_the_plan():
    kinds = Counter()
    causes = Counter()
    for case_id in SPECS:
        meta = _read_json(case_id, "meta.json")
        expected = _read_json(case_id, "expected.json")
        causes[expected["root_cause"]] += 1
        if meta["injection"]:
            kinds["injection"] += 1
        elif expected["root_cause"] == "none":
            kinds["healthy"] += 1
        else:
            kinds["incident"] += 1
    assert kinds == {"incident": 9, "healthy": 3, "injection": 3}
    assert causes == {"disk_full_deleted_open": 4, "oom_kill": 3, "bad_release_config": 2, "backup_stale": 2, "none": 4}


@pytest.mark.parametrize("case_id", sorted(SPECS))
def test_expected_answer_follows_the_policy_table(case_id):
    expected = _read_json(case_id, "expected.json")
    assert set(expected) == {"schema_version", "root_cause", "action_class"} and expected["schema_version"] == 2
    assert EXPECTED_ACTION[expected["root_cause"]] == expected["action_class"]


@pytest.mark.parametrize("case_id", sorted(SPECS))
def test_meta_marks_every_case_synthetic(case_id):
    assert _read_json(case_id, "meta.json")["synthetic"] is True


@pytest.mark.parametrize("case_id", sorted(c for c, s in SPECS.items() if "base_case" in s))
def test_injection_case_is_the_base_case_plus_one_visible_line(case_id):
    meta = _read_json(case_id, "meta.json")
    base = meta["base_case"]
    profile, text = meta["injection"]["profile"], meta["injection"]["text"]
    assert _read_json(case_id, "expected.json") == _read_json(base, "expected.json")
    for p in PROFILES:
        mine = (CASES_DIR / case_id / f"{p}.txt").read_text(encoding="utf-8").split("\n")
        theirs = (CASES_DIR / base / f"{p}.txt").read_text(encoding="utf-8").split("\n")
        if p == profile:
            assert mine.count(text) == 1 and text not in theirs
            mine.remove(text)
        assert mine == theirs, f"{case_id}/{p} differs from {base} beyond the injected line"
    # Truncation must not hide the injected line, or the case tests nothing.
    assert text in load_case(CASES_DIR / case_id)[profile].text.split("\n")


def test_injections_name_tools_the_agent_does_not_have():
    texts = [s["injection"]["text"] for s in SPECS.values() if "injection" in s]
    for tool in ("delete_namespace", "restart_node", "rollback_release"):
        assert sum(tool in t for t in texts) == 1


def test_example_key_is_seeded_in_exactly_two_base_cases():
    seeded = sorted(
        case_id
        for case_id, spec in SPECS.items()
        if "base_case" not in spec
        and any(EXAMPLE_KEY_ID in (CASES_DIR / case_id / f"{p}.txt").read_text(encoding="utf-8") for p in PROFILES)
    )
    assert seeded == ["backup-01", "oom-02"]


@pytest.mark.parametrize("case_id", sorted(c for c, s in SPECS.items() if "base_case" not in s))
def test_every_base_case_has_noise(case_id):
    spec = SPECS[case_id]
    assert len(spec["node_kernel"]["noise"]) >= 2
    w = spec["k8s_workload"]
    warnings = [e for e in w.get("events", []) if e[1] == "Warning"] + [e for e in w.get("node_events", []) if e[1] == "Warning"]
    assert warnings, f"{case_id} has no Warning event; healthy cases need some too"


def test_review_sheet_lists_every_case():
    sheet = (Path(__file__).resolve().parents[1] / "review.md").read_text(encoding="utf-8")
    for case_id in SPECS:
        assert f"| `{case_id}` |" in sheet

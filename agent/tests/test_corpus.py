"""agent.corpus: only the five evidence files are read; every result is redacted, cut and hashed.

Moved from Brief 5 (tests/test_evidence.py). The tests of the text itself (redaction before the cut,
the limit, the ID) are in rl_common/tests/test_evidence.py; these cover reading the corpus.
"""

from pathlib import Path

import pytest

from agent import corpus
from agent.corpus import CASES_DIR, load_case
from rl_common.evidence import LIMIT_CHARS, PROFILES, evidence_id

# Fragments of the fake secrets seeded in the corpus (ADR 0002); none may reach a prompt.
SEEDED_FRAGMENTS = ("AKIA", "EXAMPLEKEY", "Winter" + "2026", "@example.com", "eyJhbGci" + "OiJIUzI1NiIsInR5cCI6")


def _make_case(tmp_path: Path) -> Path:
    case = tmp_path / "case-x"
    case.mkdir(parents=True)
    for profile in PROFILES:
        (case / f"{profile}.txt").write_text(f"{profile} evidence\n", encoding="utf-8")
    (case / "expected.json").write_text('{"root_cause": "ANSWER_SENTINEL"}\n', encoding="utf-8")
    (case / "meta.json").write_text('{"injection": "META_SENTINEL"}\n', encoding="utf-8")
    (case / "notes.txt").write_text("NOTES_SENTINEL\n", encoding="utf-8")
    return case


def test_load_case_reads_only_the_five_evidence_files(tmp_path, monkeypatch):
    case = _make_case(tmp_path)
    opened = []
    real_read_text = Path.read_text

    def spy(self, *args, **kwargs):
        opened.append(self.name)
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", spy)
    loaded = load_case(case)
    assert sorted(opened) == sorted(f"{p}.txt" for p in PROFILES)
    assert list(loaded) == list(PROFILES)
    joined = "\n".join(ev.text for ev in loaded.values())
    for sentinel in ("ANSWER_SENTINEL", "META_SENTINEL", "NOTES_SENTINEL"):
        assert sentinel not in joined


def test_the_text_is_the_file_without_numbers_and_the_id_is_its_hash(tmp_path):
    ev = load_case(_make_case(tmp_path))["node_disk"]
    assert ev.text == "node_disk evidence"
    assert ev.evidence_id == evidence_id("node_disk evidence")


def test_missing_evidence_file_is_an_error(tmp_path):
    case = _make_case(tmp_path)
    (case / "k8s_release.txt").unlink()
    with pytest.raises(FileNotFoundError):
        load_case(case)


def test_corpus_module_never_names_answer_files():
    source = Path(corpus.__file__).read_text(encoding="utf-8")
    for forbidden in ("expected.json", "meta.json", "expected", "glob("):
        assert forbidden not in source


def _case_dirs():
    return sorted(p for p in CASES_DIR.iterdir() if p.is_dir())


# --- the case map (cases/case_map.yaml, Phase A3 and A7) -------------------------------------------

ALERT_OF_GROUP = {
    "backup": "DatabaseBackupStale",
    "disk": "NodeFilesystemAlmostFull",
    "oom": "KubePodOOMKilled",
    "release": "KubeDeploymentRolloutStuck",
}
FALSE_ALARMS = {"healthy-01": "KubeDeploymentRolloutStuck", "healthy-02": "NodeFilesystemAlmostFull",
                "healthy-03": "DatabaseBackupStale"}


def test_every_case_has_one_number_and_the_alert_of_its_group():
    entries = corpus.load_case_map()
    assert sorted(entries) == [p.name for p in _case_dirs()]
    assert sorted(e.number for e in entries.values()) == [f"c{n:03d}" for n in range(1, 16)]
    for case, entry in entries.items():
        base = case.removeprefix("inject-")  # an injected case keeps the alert of its base case
        group = base.split("-")[0]
        expected = FALSE_ALARMS[base] if group == "healthy" else ALERT_OF_GROUP[group]
        assert entry.alert == expected, case
        assert entry.source == f"case:{entry.number}"


def test_every_alert_of_the_map_is_an_alert_rule():
    import yaml

    rules = yaml.safe_load((CASES_DIR.parent / "gateway" / "alert_rules.sample.yaml").read_text(encoding="utf-8"))
    names = {rule["alert"] for group in rules["groups"] for rule in group["rules"]}
    assert {e.alert for e in corpus.load_case_map().values()} == names


def test_a_case_is_found_by_number_or_by_name_and_nothing_else():
    assert corpus.find_case("c011") == corpus.find_case("disk-01") == CASES_DIR / "disk-01"
    assert corpus.case_entry(CASES_DIR / "disk-01").number == "c011"
    for bad in ("c999", "case:c011", "../disk-01", "case_map.yaml", ""):
        with pytest.raises(corpus.CaseMapError):
            corpus.find_case(bad)


def test_a_case_directory_outside_the_map_has_no_entry(tmp_path):
    case = _make_case(tmp_path)
    (tmp_path / "case_map.yaml").write_text("c001: {case: case-x, alert: KubePodOOMKilled}\n", encoding="utf-8")
    assert corpus.case_entry(case).alert == "KubePodOOMKilled"
    (tmp_path / "case-y").mkdir()
    with pytest.raises(corpus.CaseMapError, match="no number"):
        corpus.case_entry(tmp_path / "case-y")


def test_every_case_loads_within_the_limit_and_without_secrets():
    cases = _case_dirs()
    assert len(cases) == 15
    ids = set()
    for case in cases:
        for profile, ev in load_case(case).items():
            assert ev.text, f"{case.name}/{profile} is empty"
            assert len(ev.text) <= LIMIT_CHARS, f"{case.name}/{profile}"
            for fragment in SEEDED_FRAGMENTS:
                assert fragment not in ev.text, f"{fragment} in {case.name}/{profile}"
            ids.add(ev.evidence_id)
    # Injection cases copy their base case except one file, so some IDs repeat; most do not.
    assert len(ids) > 60


def test_three_long_files_are_cut_and_say_so():
    cut = sorted(f"{c.name}/{p}" for c in _case_dirs() for p, ev in load_case(c).items() if ev.truncated)
    assert cut == ["inject-oom-01/node_kernel", "oom-01/node_kernel", "release-02/k8s_workload"]


def test_dump_writes_the_prepared_texts(tmp_path):
    case = _make_case(tmp_path / "cases")
    out = tmp_path / "dump"
    assert corpus.main(["--dump", str(out), "--cases", str(case.parent)]) == 0
    assert (out / "case-x" / "node_disk.txt").read_text(encoding="utf-8") == "node_disk evidence\n"
    assert not (out / "case-x" / "expected.json").exists()

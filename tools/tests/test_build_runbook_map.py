"""tools/build_runbook_map.py: the stand-in rules build, and every malformed input stops the build."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

from rl_common.schema import RUNBOOK_STEPS

SPEC = importlib.util.spec_from_file_location("build_runbook_map_tool", Path(__file__).resolve().parent.parent / "build_runbook_map.py")
brm = importlib.util.module_from_spec(SPEC)
sys.modules["build_runbook_map_tool"] = brm
SPEC.loader.exec_module(brm)

BASE = brm.BASE_URL
ALERTS = ["DatabaseBackupStale", "KubeDeploymentRolloutStuck", "KubePodOOMKilled", "NodeFilesystemAlmostFull"]


def test_the_sample_rules_give_four_alerts_each_with_its_runbook():
    runbook_map = brm.build()
    assert list(runbook_map) == ALERTS
    for alert, entry in runbook_map.items():
        assert entry["url"].startswith(BASE)
        assert entry["text"].startswith(f"# {alert}\n")
        assert "Stand-in runbook" in entry["text"]


def test_every_runbook_file_is_used_once():
    used = sorted(entry["url"][len(BASE) :] for entry in brm.build().values())
    assert used == sorted(p.name for p in brm.RUNBOOKS.glob("*.md"))


def test_the_runbook_steps_of_schema_2_each_appear_in_one_runbook():
    texts = [entry["text"] for entry in brm.build().values()]
    for step in RUNBOOK_STEPS:
        assert sum(f"`{step}`" in text for text in texts) == 1, step


def test_render_is_stable_json_with_lf_line_ends():
    text = brm.render(brm.build())
    assert text == brm.render(brm.build())
    assert "\r" not in text and text.endswith("}\n")
    assert json.loads(text) == brm.build()


def _write(tmp_path: Path, rules: str, runbooks: dict[str, str] | None = None) -> tuple[Path, Path]:
    folder = tmp_path / "runbooks"
    folder.mkdir()
    for name, text in (runbooks if runbooks is not None else {"a.md": "# A\n"}).items():
        (folder / name).write_text(text, encoding="utf-8")
    path = tmp_path / "rules.yaml"
    path.write_text(rules, encoding="utf-8")
    return path, folder


def _rule(alert: str, url: str | None = BASE + "a.md") -> str:
    annotations = f"\n        annotations:\n          runbook_url: {url}" if url is not None else ""
    return f"      - alert: {alert}\n        expr: up == 0{annotations}\n"


def _rules(*rules: str) -> str:
    return "groups:\n  - name: g\n    rules:\n" + "".join(rules)


def test_recording_rules_are_skipped_and_a_repeated_alert_with_one_url_is_kept(tmp_path):
    rules, folder = _write(tmp_path, _rules("      - record: job:up:sum\n        expr: sum(up)\n", _rule("A"), _rule("A")))
    assert brm.build(rules, folder, BASE) == {"A": {"url": BASE + "a.md", "text": "# A"}}


@pytest.mark.parametrize(
    "rules, runbooks, message",
    [
        ("alerts: []\n", None, "not a Prometheus rule file"),
        ("groups:\n  - name: g\n", None, "without a list `rules`"),
        (_rules("      - record: x\n        expr: up\n"), None, "no alerting rule"),
        (_rules(_rule("A", url=None)), None, "no annotations.runbook_url"),
        (_rules(_rule("'bad alert'")), None, "alert pattern"),
        (_rules(_rule("A"), _rule("A", BASE + "b.md")), {"a.md": "# A", "b.md": "# B"}, "two different runbook URLs"),
        (_rules(_rule("A", "https://example.com/a.md")), None, "is not <name>.md under"),
        (_rules(_rule("A", BASE + "../secrets.md")), None, "is not <name>.md under"),
        (_rules(_rule("A", BASE + "sub/a.md")), None, "is not <name>.md under"),
        (_rules(_rule("A", BASE + "a.txt")), None, "is not <name>.md under"),
        (_rules(_rule("A", BASE + "missing.md")), None, "cannot read missing.md"),
        (_rules(_rule("A")), {"a.md": "  \n"}, "a.md is empty"),
        ("groups: [\n", None, "cannot read the rule file"),
    ],
)
def test_malformed_input_stops_the_build(tmp_path, rules, runbooks, message):
    path, folder = _write(tmp_path, rules, runbooks)
    with pytest.raises(brm.MapError, match=message):
        brm.build(path, folder, BASE)


def test_a_runbook_that_is_not_utf8_stops_the_build(tmp_path):
    path, folder = _write(tmp_path, _rules(_rule("A")))
    (folder / "a.md").write_bytes(b"# A\n\xff\n")
    with pytest.raises(brm.MapError, match="UnicodeDecodeError"):
        brm.build(path, folder, BASE)


def test_main_writes_the_map_and_refuses_bad_rules_with_exit_2(tmp_path, capsys):
    out = tmp_path / "out" / "runbook_map.json"
    assert brm.main(["--out", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8")) == brm.build()
    path, folder = _write(tmp_path, _rules(_rule("A", url=None)))
    assert brm.main(["--rules", str(path), "--runbooks", str(folder)]) == 2
    assert "no annotations.runbook_url" in capsys.readouterr().err

"""Tests of tools/release_pr.py: the artifact writer of the workflow and the pull request opener."""

import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

import release_pr

FIXTURE = Path(__file__).resolve().parents[2] / "infra-agent" / "tests" / "fixtures" / "release.json"


def release():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_write_artifact_checks_and_writes_release_json(tmp_path, capsys):
    out = tmp_path / "release-json"
    assert release_pr.main(["write-artifact", "--out", str(out)], {"RELEASE_JSON": json.dumps(release())}) == 0
    assert json.loads((out / "release.json").read_text(encoding="utf-8")) == release()
    assert "release 2026.12.17-1" in capsys.readouterr().out


@pytest.mark.parametrize("value, message", [
    ("not json", "not JSON"),
    (json.dumps({**release(), "s3_version_id": "tfstate-x"}), "names a bucket"),
    (json.dumps({"version": "1"}), "missing key"),
])
def test_write_artifact_refuses_a_bad_release(tmp_path, capsys, value, message):
    assert release_pr.main(["write-artifact", "--out", str(tmp_path / "o")], {"RELEASE_JSON": value}) == 1
    assert message in capsys.readouterr().err and not (tmp_path / "o").exists()


class Fake:
    """git and gh: records commands; `gh run download` copies the fixture (or a changed one) to --dir."""

    def __init__(self, artifact=None, dirty="", on_main_sha=None, ancestor=True, info=None):
        self.calls = []
        self.info = info if info is not None else {"workflowName": "release", "headBranch": "main", "conclusion": "success"}
        self.artifact = artifact if artifact is not None else release()
        self.dirty, self.ancestor = dirty, ancestor
        self.on_main_sha = on_main_sha or "f" * 40

    def __call__(self, command, cwd=None, capture_output=True, text=True, check=False):
        self.calls.append(command)
        tool, args = command[0], command[1:]
        ok = lambda out="": SimpleNamespace(returncode=0, stdout=out, stderr="")  # noqa: E731
        if tool == "gh" and args[:2] == ["run", "view"]:
            return ok(json.dumps(self.info))
        if tool == "gh" and args[:2] == ["run", "download"]:
            folder = Path(args[args.index("--dir") + 1])
            (folder / "release.json").write_text(json.dumps(self.artifact), encoding="utf-8")
            return ok()
        if tool == "gh" and args[:2] == ["pr", "create"]:
            return ok("https://github.com/pdobesh/project47/pull/99\n")
        if tool == "git" and args[0] == "status":
            return ok(self.dirty)
        if tool == "git" and args[0] == "rev-parse":
            return ok(self.on_main_sha)
        if tool == "git" and args[0] == "merge-base":
            return SimpleNamespace(returncode=0 if self.ancestor else 1, stdout="", stderr="not ancestor")
        return ok()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    (tmp_path / "agent").mkdir()
    monkeypatch.setattr(release_pr, "REPO", tmp_path)
    return tmp_path


def run_id():
    return release()["published_by_run"]


def test_the_release_pull_request_is_opened_from_origin_main(repo, capsys):
    fake = Fake()
    assert release_pr.main([run_id()], {}, fake) == 0
    commands = [" ".join(c[:3]) for c in fake.calls]
    assert "git switch --create" in " ".join(commands)
    switch = next(c for c in fake.calls if c[:3] == ["git", "switch", "--create"])
    assert switch[3:] == ["release/2026.12.17-1", "origin/main"]
    assert json.loads((repo / "agent" / "release.json").read_text(encoding="utf-8")) == release()
    push = next(c for c in fake.calls if c[:2] == ["git", "push"])
    assert push[-1] == "release/2026.12.17-1" and "--force" not in push and "-f" not in push
    create = next(c for c in fake.calls if c[:3] == ["gh", "pr", "create"])
    assert "--base" in create and "main" in create
    assert "pull/99" in capsys.readouterr().out


def test_a_run_that_published_another_zip_is_refused(repo, capsys):
    fake = Fake(artifact={**release(), "published_by_run": "99999999999"})
    assert release_pr.main([run_id()], {}, fake) == 1
    assert "another run" in capsys.readouterr().err
    assert not any(c[:2] == ["git", "push"] for c in fake.calls)


def test_a_commit_that_is_not_on_origin_main_is_refused(repo, capsys):
    fake = Fake(ancestor=False)
    assert release_pr.main([run_id()], {}, fake) == 1
    assert "not on origin/main" in capsys.readouterr().err
    assert not any(c[:2] == ["git", "push"] for c in fake.calls)


def test_a_dirty_tree_and_a_bad_run_id_are_refused(repo, capsys):
    assert release_pr.main([run_id()], {}, Fake(dirty=" M agent/x.py")) == 1
    assert "changes" in capsys.readouterr().err
    assert release_pr.main(["12"], {}, Fake()) == 1


def test_an_invalid_artifact_is_refused_before_any_branch(repo, capsys):
    fake = Fake(artifact={**release(), "model_id": "x"})
    assert release_pr.main([run_id()], {}, fake) == 1
    assert not any(c[:2] == ["git", "switch"] for c in fake.calls)


@pytest.mark.parametrize("info", [
    {"workflowName": "package", "headBranch": "main", "conclusion": "success"},
    {"workflowName": "release", "headBranch": "feature", "conclusion": "success"},
    {"workflowName": "release", "headBranch": "main", "conclusion": "failure"},
    {},
])
def test_only_a_successful_release_run_on_main_is_used(repo, capsys, info):
    fake = Fake(info=info)
    assert release_pr.main([run_id()], {}, fake) == 1
    assert "successful run of release.yml on main" in capsys.readouterr().err
    assert not any(c[:2] == ["gh", "run"] and c[2] == "download" for c in fake.calls)

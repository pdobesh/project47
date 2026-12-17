import io
import json
import urllib.error

import pytest

import pr_comment
from pr_comment import BOT, MARKER, build_body, fenced, main, outcome, shorten

ACCOUNT = "111122223333"
HEAD = "0123456789abcdef0123456789abcdef01234567"
ENV = {
    "GITHUB_TOKEN": "token-value",
    "GITHUB_REPOSITORY": "pdobesh/project47",
    "GITHUB_API_URL": "https://api.github.com",
    "GITHUB_SERVER_URL": "https://github.com",
    "GITHUB_RUN_ID": "4242",
    "GITHUB_RUN_ATTEMPT": "1",
    "HEAD_SHA": HEAD,
    "MASK_ACCOUNT_ID": ACCOUNT,
}
STATS = {"summary": "4 to add, 0 to change, 0 to destroy", "cost": "cost at this size (x)",
         "counts": {}, "types": {}}


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeGitHub:
    """Records the API calls; serves a fixed list of existing comments."""

    def __init__(self, comments=None, fail_with=None):
        self.comments = comments or []
        self.fail_with = fail_with
        self.calls = []

    def __call__(self, request, timeout):
        body = json.loads(request.data) if request.data else None
        self.calls.append((request.get_method(), request.full_url, body, dict(request.header_items())))
        if self.fail_with:
            raise urllib.error.HTTPError(request.full_url, self.fail_with, "error", {}, None)
        if request.get_method() == "GET":
            page = int(request.full_url.rsplit("page=", 1)[1])
            data = self.comments[(page - 1) * 100:page * 100]
        else:
            data = {"id": 99, "html_url": "https://github.com/pdobesh/project47/pull/7#issuecomment-99"}
        return FakeResponse(json.dumps(data).encode())


@pytest.fixture
def github(monkeypatch):
    def install(**kwargs):
        fake = FakeGitHub(**kwargs)
        monkeypatch.setattr(pr_comment.urllib.request, "urlopen", fake)
        return fake
    return install


def write_inputs(tmp_path, log="Plan: 4 to add\n"):
    log_file = tmp_path / "tf.log"
    log_file.write_text(log, encoding="utf-8")
    stats_file = tmp_path / "stats.json"
    stats_file.write_text(json.dumps(STATS), encoding="utf-8")
    return ["--log", str(log_file), "--stats", str(stats_file)]


@pytest.mark.parametrize("init_code, plan_code, expected, failed", [
    ("0", "0", "No changes", False),
    ("0", "2", "Plan: 4 to add, 0 to change, 0 to destroy.", False),
    ("0", "1", "`terraform plan` failed (exit code 1)", True),
    ("1", "", "`terraform init` failed (exit code 1)", True),
    ("", "", "stopped before `terraform init`", True),
])
def test_outcome(init_code, plan_code, expected, failed):
    result, is_failure = outcome(init_code, plan_code, STATS)
    assert expected in result and is_failure is failed


def test_body_has_marker_links_and_closed_details_on_success():
    body = build_body("0", "2", "Plan: 4 to add\n", STATS, ENV)
    assert body.startswith(MARKER + "\n")
    assert "**Cost:** cost at this size" in body
    assert f"head commit `{HEAD[:12]}`" in body
    assert "(https://github.com/pdobesh/project47/actions/runs/4242/attempts/1)" in body
    assert "<details><summary>" in body and "```text\nPlan: 4 to add\n```" in body


def test_failure_opens_the_details_and_shows_no_cost():
    body = build_body("0", "1", "Error: Unable to access object\n", STATS, ENV)
    assert "<details open>" in body and "**Cost:**" not in body


def test_fence_is_longer_than_any_backticks_in_the_log():
    assert fenced("a ```` b").startswith("`````text\n")
    assert fenced("plain").startswith("```text\n")


def test_long_logs_are_cut_in_the_middle():
    text = "A" * 30_000 + "B" * 40_000
    short = shorten(text)
    assert len(short) < 60_100 and short.startswith("A") and short.endswith("B")
    assert "[... 10000 characters cut ...]" in short


def test_creates_a_comment_and_masks_the_whole_body(tmp_path, github):
    fake = github()
    log = f"arn:aws:logs:eu-north-1:{ACCOUNT}:log-group:/rl/agent/demo\nid 222233334444\n"
    assert main(["--pr", "7", "--init-code", "0", "--plan-code", "2", *write_inputs(tmp_path, log)], ENV) == 0
    method, url, body, headers = fake.calls[-1]
    assert (method, url) == ("POST", "https://api.github.com/repos/pdobesh/project47/issues/7/comments")
    assert ACCOUNT not in body["body"] and "222233334444" not in body["body"]
    assert "arn:aws:logs:eu-north-1:<account-id>:log-group:/rl/agent/demo" in body["body"]
    assert headers["Authorization"] == "Bearer token-value"


def test_updates_only_its_own_comment(tmp_path, github):
    comments = [
        {"id": 1, "user": {"login": "someone"}, "body": MARKER + "\nforged"},
        *[{"id": 10 + i, "user": {"login": BOT}, "body": "other bot comment"} for i in range(100)],
        {"id": 500, "user": {"login": BOT}, "body": MARKER + "\nold plan"},
    ]
    fake = github(comments=comments)
    assert main(["--pr", "7", "--plan-code", "0", "--init-code", "0", *write_inputs(tmp_path)], ENV) == 0
    assert [c[0] for c in fake.calls] == ["GET", "GET", "PATCH"]
    assert fake.calls[-1][1] == "https://api.github.com/repos/pdobesh/project47/issues/comments/500"


def test_api_errors_fail_without_printing_the_token(tmp_path, github, capsys):
    github(fail_with=403)
    assert main(["--pr", "7", *write_inputs(tmp_path)], ENV) == 1
    err = capsys.readouterr().err
    assert "returned 403" in err and "token-value" not in err


@pytest.mark.parametrize("args, env, message", [
    (["--pr", "7;rm"], ENV, "pull request number"),
    (["--pr", "0"], ENV, "pull request number"),
    (["--pr", "7"], {**ENV, "MASK_ACCOUNT_ID": "123"}, "12 digits"),
    (["--pr", "7"], {**ENV, "GITHUB_TOKEN": ""}, "GITHUB_TOKEN"),
    (["--pr", "7"], {**ENV, "GITHUB_API_URL": "http://api.github.com"}, "https"),
    (["--pr", "7"], {**ENV, "GITHUB_REPOSITORY": "x"}, "GITHUB_REPOSITORY"),
])
def test_refusals(tmp_path, github, capsys, args, env, message):
    fake = github()
    assert main([*args, *write_inputs(tmp_path)], env) in (1, 2)
    assert message in capsys.readouterr().err
    assert fake.calls == []


def test_missing_log_and_stats_still_post(tmp_path, github):
    fake = github()
    assert main(["--pr", "7", "--log", str(tmp_path / "none.log"), "--stats", str(tmp_path / "none.json")], ENV) == 0
    assert "No output was captured" in fake.calls[-1][2]["body"]

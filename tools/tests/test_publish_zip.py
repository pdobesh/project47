"""Tests of tools/publish_zip.py with a fake AWS CLI: upload, reuse and every refusal."""

import base64
import hashlib
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

import ci_aws
import publish_zip
from release_json import validate

ACCOUNT = "111122223333"
SHA = "c" * 40
NOW = datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc)


def zip_facts(data=b"PK-zip-bytes"):
    digest = hashlib.sha256(data)
    return data, digest.hexdigest(), base64.b64encode(digest.digest()).decode()


def make_inputs(tmp_path, **changes):
    data, hex_, b64 = zip_facts()
    draft = {
        "git_sha": SHA, "git_dirty": False, "zip_sha256": hex_, "zip_sha256_base64": b64, "zip_bytes": len(data),
        "s3_key": "agent/agent.zip", "prompt_hash": "a" * 64, "tool_manifest_hash": "b" * 64,
        "policy_hash": "d" * 64, "model_id": "amazon.nova-lite-v1:0", "runtime": "PYTHON_3_13",
    }
    draft.update(changes)
    (tmp_path / "agent.zip").write_bytes(data)
    (tmp_path / "release.draft.json").write_text(json.dumps(draft), encoding="utf-8")
    env = {"ACCOUNT_ID": ACCOUNT, "GITHUB_SHA": SHA, "GITHUB_RUN_ID": "9001", "GITHUB_RUN_NUMBER": "7",
           "GITHUB_OUTPUT": str(tmp_path / "out"), "GITHUB_STEP_SUMMARY": str(tmp_path / "summary")}
    argv = ["--zip", str(tmp_path / "agent.zip"), "--draft", str(tmp_path / "release.draft.json"),
            "--expect-sha256", hex_]
    return argv, env, hex_, b64


class FakeAws:
    def __init__(self, head=None, head_error=None, put_answer=None):
        self.calls = []
        self.head, self.head_error, self.put_answer = head, head_error, put_answer

    def __call__(self, command, **kwargs):
        args = command[1:]
        self.calls.append(args)
        if args[:2] == ["s3api", "head-object"]:
            if self.head_error:
                return SimpleNamespace(returncode=254, stdout="", stderr=self.head_error)
            return SimpleNamespace(returncode=0, stdout=json.dumps(self.head), stderr="")
        if args[:2] == ["s3api", "put-object"]:
            answer = self.put_answer
            if answer is None:
                answer = {"ChecksumSHA256": args[args.index("--checksum-sha256") + 1], "VersionId": "v-new.1"}
            return SimpleNamespace(returncode=0, stdout=json.dumps(answer), stderr="")
        raise AssertionError(args)

    def puts(self):
        return [c for c in self.calls if c[:2] == ["s3api", "put-object"]]


def release_of(tmp_path):
    line = [x for x in (tmp_path / "out").read_text(encoding="utf-8").splitlines() if x.startswith("release_json=")][0]
    return json.loads(line.split("=", 1)[1])


def test_a_new_zip_is_uploaded_with_its_checksum_and_release_json_is_written(tmp_path):
    argv, env, hex_, b64 = make_inputs(tmp_path)
    fake = FakeAws(head_error="An error occurred (403) when calling the HeadObject operation: Forbidden")
    assert publish_zip.main(argv, env, fake, NOW) == 0
    put = fake.puts()[0]
    assert put[put.index("--checksum-algorithm") + 1] == "SHA256" and put[put.index("--checksum-sha256") + 1] == b64
    assert put[put.index("--bucket") + 1] == f"rl-artifacts-{ACCOUNT}-eu-north-1"
    release = release_of(tmp_path)
    assert validate(release) == []
    assert release["version"] == "2026.12.17-7" and release["s3_version_id"] == "v-new.1"
    assert release["published_by_run"] == "9001" and release["zip_sha256"] == hex_
    text = (tmp_path / "out").read_text(encoding="utf-8") + (tmp_path / "summary").read_text(encoding="utf-8")
    assert ACCOUNT not in text and "rl-artifacts-" not in text
    assert "python tools/release_pr.py 9001" in text


def test_the_s3_version_that_already_holds_the_zip_is_reused(tmp_path):
    argv, env, hex_, b64 = make_inputs(tmp_path)
    fake = FakeAws(head={"ChecksumSHA256": b64, "VersionId": "v-old.1"})
    assert publish_zip.main(argv, env, fake, NOW) == 0
    assert fake.puts() == []
    assert release_of(tmp_path)["s3_version_id"] == "v-old.1"


def test_a_different_object_under_the_key_is_replaced_by_a_new_version(tmp_path):
    argv, env, _, _ = make_inputs(tmp_path)
    fake = FakeAws(head={"ChecksumSHA256": "other=", "VersionId": "v-old.1"})
    assert publish_zip.main(argv, env, fake, NOW) == 0
    assert len(fake.puts()) == 1 and release_of(tmp_path)["s3_version_id"] == "v-new.1"


def test_another_head_error_stops_the_job(tmp_path):
    argv, env, _, _ = make_inputs(tmp_path)
    fake = FakeAws(head_error="Could not connect to the endpoint URL")
    with pytest.raises(ci_aws.Failure, match="head-object failed"):
        publish_zip.main(argv, env, fake, NOW)
    assert fake.puts() == []


@pytest.mark.parametrize("draft_change, message", [
    ({"zip_sha256": "e" * 64}, "release.draft.json"),
    ({"zip_sha256_base64": "AAAA"}, "release.draft.json"),
    ({"zip_bytes": 3}, "size differs"),
    ({"git_dirty": True}, "not clean"),
    ({"git_sha": "d" * 40}, "not made at this commit"),
    ({"s3_key": "../agent.zip"}, "under agent/"),
    ({"s3_key": "other/agent.zip"}, "under agent/"),
])
def test_a_zip_that_does_not_match_its_draft_is_never_uploaded(tmp_path, draft_change, message):
    argv, env, _, _ = make_inputs(tmp_path, **draft_change)
    fake = FakeAws(head_error="Forbidden")
    with pytest.raises(ci_aws.Failure, match=message):
        publish_zip.main(argv, env, fake, NOW)
    assert fake.puts() == []


def test_the_hash_of_the_package_job_must_match(tmp_path):
    argv, env, _, _ = make_inputs(tmp_path)
    argv[-1] = "f" * 64
    fake = FakeAws(head_error="Forbidden")
    with pytest.raises(ci_aws.Failure, match="package job reported"):
        publish_zip.main(argv, env, fake, NOW)
    argv[-1] = "nothex"
    with pytest.raises(ci_aws.Failure, match="not a SHA-256"):
        publish_zip.main(argv, env, fake, NOW)
    assert fake.puts() == []


def test_s3_must_confirm_the_checksum_and_return_a_version_id(tmp_path):
    argv, env, _, _ = make_inputs(tmp_path)
    with pytest.raises(ci_aws.Failure, match="did not confirm"):
        publish_zip.main(argv, env, FakeAws(head_error="Forbidden", put_answer={"VersionId": "v1"}), NOW)
    _, _, b64 = zip_facts()
    with pytest.raises(ci_aws.Failure, match="must be versioned"):
        publish_zip.main(argv, env, FakeAws(head_error="Forbidden", put_answer={"ChecksumSHA256": b64}), NOW)


def test_run_number_and_run_id_must_be_numbers(tmp_path):
    argv, env, _, _ = make_inputs(tmp_path)
    env["GITHUB_RUN_NUMBER"] = "x"
    with pytest.raises(ci_aws.Failure, match="GITHUB_RUN_NUMBER"):
        publish_zip.main(argv, env, FakeAws(head_error="Forbidden"), NOW)

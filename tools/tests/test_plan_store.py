"""Tests of tools/plan_store.py with a fake AWS CLI: the saved plan goes to S3 and is checked on the way back."""

import base64
import hashlib
import json
from types import SimpleNamespace

import pytest

import ci_aws
import plan_store

ACCOUNT = "111122223333"
ENV = {"ACCOUNT_ID": ACCOUNT, "GITHUB_RUN_ID": "5001", "GITHUB_RUN_ATTEMPT": "1"}


class FakeAws:
    """Records `aws` calls; answers like s3api, with the stored body kept in `store`."""

    def __init__(self, store=None):
        self.calls = []
        self.store = store if store is not None else {}
        self.fail_with = None

    def __call__(self, command, capture_output=True, text=True, check=False, env=None):
        assert command[0] == "aws"
        args = command[1:]
        self.calls.append(args)
        if self.fail_with:
            return SimpleNamespace(returncode=254, stdout="", stderr=self.fail_with)
        opt = {args[i]: args[i + 1] for i in range(2, len(args) - 1) if args[i].startswith("--")}
        if args[:2] == ["s3api", "put-object"]:
            with open(opt["--body"], "rb") as handle:
                self.store[opt["--key"]] = handle.read()
            return SimpleNamespace(returncode=0, stdout=json.dumps({"ChecksumSHA256": opt["--checksum-sha256"]}), stderr="")
        if args[:2] == ["s3api", "get-object"]:
            outfile = args[args.index("--output") - 1] if "--output" in args else args[-1]
            with open(outfile, "wb") as handle:
                handle.write(self.store[opt["--key"]])
            return SimpleNamespace(returncode=0, stdout="{}", stderr="")
        if args[:2] == ["s3api", "delete-object"]:
            self.store.pop(opt["--key"], None)
            return SimpleNamespace(returncode=0, stdout="{}", stderr="")
        raise AssertionError(args)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def run_put(tmp_path, data=b"plan bytes", fake=None):
    plan = tmp_path / "tfplan"
    plan.write_bytes(data)
    out = tmp_path / "output"
    env = {**ENV, "GITHUB_OUTPUT": str(out), "GITHUB_STEP_SUMMARY": str(tmp_path / "summary")}
    fake = fake or FakeAws()
    args = plan_store.parser().parse_args(["put", "--plan", str(plan)])
    plan_store.put(args, env, fake)
    return fake, out.read_text(encoding="utf-8")


def test_put_stores_the_plan_under_its_hash_and_publishes_hash_and_key(tmp_path):
    fake, output = run_put(tmp_path)
    digest = sha(b"plan bytes")
    key = f"project47/plans/{digest}-5001-1.tfplan"
    assert f"plan_sha256={digest}" in output and f"plan_key={key}" in output
    call = fake.calls[0]
    assert call[:2] == ["s3api", "put-object"]
    assert call[call.index("--bucket") + 1] == f"tfstate-{ACCOUNT}-eu-north-1"
    assert call[call.index("--checksum-sha256") + 1] == base64.b64encode(hashlib.sha256(b"plan bytes").digest()).decode()
    assert fake.store[key] == b"plan bytes"
    # the outputs and the summary carry no account ID and no bucket
    assert ACCOUNT not in output and "tfstate-" not in output
    assert ACCOUNT not in (tmp_path / "summary").read_text(encoding="utf-8")


def test_put_refuses_an_empty_plan_and_an_unconfirmed_checksum(tmp_path):
    with pytest.raises(ci_aws.Failure, match="empty"):
        run_put(tmp_path, data=b"")

    class Unconfirmed(FakeAws):
        def __call__(self, command, **kwargs):
            result = super().__call__(command, **kwargs)
            result.stdout = "{}"
            return result

    with pytest.raises(ci_aws.Failure, match="did not confirm"):
        run_put(tmp_path, fake=Unconfirmed())


def test_aws_errors_are_masked(tmp_path):
    fake = FakeAws()
    fake.fail_with = f"An error occurred (AccessDenied): arn:aws:s3:::tfstate-{ACCOUNT}-eu-north-1/x"
    with pytest.raises(ci_aws.Failure) as error:
        run_put(tmp_path, fake=fake)
    assert ACCOUNT not in str(error.value) and "<account-id>" in str(error.value)


def test_get_returns_the_plan_when_the_hash_is_the_published_one(tmp_path):
    fake, _ = run_put(tmp_path)
    digest = sha(b"plan bytes")
    key = f"project47/plans/{digest}-5001-1.tfplan"
    out = tmp_path / "fetched"
    args = plan_store.parser().parse_args(["get", "--key", key, "--sha256", digest, "--out", str(out)])
    assert plan_store.get(args, ENV, fake) == 0
    assert out.read_bytes() == b"plan bytes"


def test_get_refuses_a_plan_that_changed_in_s3_and_removes_it(tmp_path):
    fake, _ = run_put(tmp_path)
    digest = sha(b"plan bytes")
    key = f"project47/plans/{digest}-5001-1.tfplan"
    fake.store[key] = b"swapped"
    out = tmp_path / "fetched"
    args = plan_store.parser().parse_args(["get", "--key", key, "--sha256", digest, "--out", str(out)])
    with pytest.raises(ci_aws.Failure, match="SHA-256 differs"):
        plan_store.get(args, ENV, fake)
    assert not out.exists()


@pytest.mark.parametrize("key, digest, message", [
    ("project47/plans/../tfstate", "a" * 64, "expected form"),
    ("project47/infra/terraform.tfstate", "a" * 64, "expected form"),
    (f"project47/plans/{'b' * 64}-1-1.tfplan", "a" * 64, "do not belong together"),
    (f"project47/plans/{'a' * 64}-1-1.tfplan", "xyz", "not a SHA-256"),
])
def test_get_and_delete_accept_only_a_plan_key_of_this_shape(tmp_path, key, digest, message):
    args = plan_store.parser().parse_args(["get", "--key", key, "--sha256", digest, "--out", str(tmp_path / "x")])
    fake = FakeAws()
    with pytest.raises(ci_aws.Failure, match=message):
        plan_store.get(args, ENV, fake)
    assert fake.calls == []


def test_delete_removes_the_plan_and_refuses_other_keys(tmp_path):
    fake, _ = run_put(tmp_path)
    key = next(iter(fake.store))
    args = plan_store.parser().parse_args(["delete", "--key", key])
    assert plan_store.delete(args, ENV, fake) == 0 and fake.store == {}
    bad = plan_store.parser().parse_args(["delete", "--key", "project47/infra-agent/terraform.tfstate"])
    with pytest.raises(ci_aws.Failure):
        plan_store.delete(bad, ENV, fake)


def test_stamp_writes_the_start_time_to_the_summary(tmp_path, capsys):
    summary = tmp_path / "summary"
    plan_store.stamp(None, {"GITHUB_STEP_SUMMARY": str(summary)})
    assert "apply_started_at=" in capsys.readouterr().out
    assert summary.read_text(encoding="utf-8").startswith("apply_started_at: `20")


def test_the_account_id_must_be_twelve_digits():
    with pytest.raises(ci_aws.Failure, match="ACCOUNT_ID"):
        ci_aws.state_bucket({"ACCOUNT_ID": "1234"})


def test_main_turns_a_failure_into_exit_code_one(tmp_path, capsys):
    code = ci_aws.run_main(plan_store.main, ["delete", "--key", "nope"])
    assert code == 1 and "expected form" in capsys.readouterr().err

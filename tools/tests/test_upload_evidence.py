"""tools/upload_evidence.py with a fake boto3 session: no AWS, no network."""

import importlib.util
import sys
from pathlib import Path

import pytest

from rl_common.evidence import PROFILES

SPEC = importlib.util.spec_from_file_location("upload_evidence_tool", Path(__file__).resolve().parent.parent / "upload_evidence.py")
upload = importlib.util.module_from_spec(SPEC)
sys.modules["upload_evidence_tool"] = upload
SPEC.loader.exec_module(upload)

ACCOUNT = "111122223333"
BUCKET = f"rl-evidence-{ACCOUNT}-eu-north-1"
CASE_NAMES = sorted(p.name for p in upload.CASES_DIR.iterdir() if p.is_dir())


# --- the committed map ----------------------------------------------------------------------------


def test_the_map_numbers_every_case_once_from_c001():
    case_map = upload.load_map()
    assert sorted(case_map) == CASE_NAMES
    assert sorted(case_map.values()) == [f"c{n:03d}" for n in range(1, len(CASE_NAMES) + 1)]


def test_case_numbers_pass_the_source_check_of_the_cases_tool():
    """Decision S5: source is ^case:c[0-9]{3}$ on the cases gateway."""
    import re

    for number in upload.load_map().values():
        assert re.fullmatch(r"case:c[0-9]{3}", f"case:{number}")


def test_all_uploads_75_text_files_and_no_key_names_a_case():
    uploads = upload.plan([str(upload.CASES_DIR / c) for c in CASE_NAMES], upload.load_map())
    assert len(uploads) == 15 * 5
    for item in uploads:
        prefix, number, name = item.key.split("/")
        assert upload.CASE_KEY.fullmatch(item.key) and prefix == "cases"
        assert upload.NUMBER.fullmatch(number), item.key  # the case segment is a number, never a name
        assert name in {f"{p}.txt" for p in PROFILES}  # profile names only, the same for every case
        assert not any(case in item.key for case in CASE_NAMES), item.key
        assert item.path.name == name


def test_the_map_itself_is_never_uploaded():
    with pytest.raises(upload.UploadError, match="only the evidence files"):
        upload.plan([str(upload.CASE_MAP)], upload.load_map())


def test_dry_run_prints_keys_and_calls_no_aws(capsys):
    def no_session(**_):
        raise AssertionError("a dry run must not create a session")

    assert upload.main(["--dry-run", "--all"], session_factory=no_session) == 0
    out = capsys.readouterr().out
    assert "cases/c011/node_disk.txt  <-  cases/disk-01/node_disk.txt" in out
    assert out.endswith("75 files; dry run, nothing uploaded\n")


# --- a small tree ---------------------------------------------------------------------------------


def entry(case: str, alert: str = "KubePodOOMKilled") -> str:
    return f"{{case: {case}, alert: {alert}}}"


@pytest.fixture
def tree(tmp_path):
    cases = tmp_path / "cases"
    for name in ("alpha", "beta"):
        (cases / name).mkdir(parents=True)
        for profile in PROFILES:
            (cases / name / f"{profile}.txt").write_text(f"{name} {profile}\n", encoding="utf-8")
        (cases / name / "expected.json").write_text("{}", encoding="utf-8")
    (cases / "case_map.yaml").write_text(f"c001: {entry('beta')}\nc002: {entry('alpha')}\n", encoding="utf-8")
    return cases


def test_a_directory_gives_its_five_evidence_files_only(tree):
    case_map = upload.load_map(tree / "case_map.yaml", tree)
    uploads = upload.plan([str(tree / "alpha")], case_map, tree)
    assert [u.key for u in uploads] == sorted(f"cases/c002/{p}.txt" for p in PROFILES)


def test_one_evidence_file_and_duplicates(tree):
    case_map = upload.load_map(tree / "case_map.yaml", tree)
    one = str(tree / "beta" / "node_kernel.txt")
    assert [u.key for u in upload.plan([one, one], case_map, tree)] == ["cases/c001/node_kernel.txt"]


@pytest.mark.parametrize(
    "name, message",
    [
        ("alpha/expected.json", "only the evidence files"),
        ("alpha/notes.txt", "only the evidence files"),
        ("missing", "no such file"),
        ("gamma", "has no number"),
        ("alpha/sub", "not a case directory"),
    ],
)
def test_anything_else_stops_before_an_upload(tree, name, message):
    (tree / "alpha" / "notes.txt").write_text("x", encoding="utf-8")
    (tree / "gamma").mkdir()
    (tree / "alpha" / "sub").mkdir()
    case_map = upload.load_map(tree / "case_map.yaml", tree)
    with pytest.raises(upload.UploadError, match=message):
        upload.plan([str(tree / "beta"), str(tree / name)], case_map, tree)


def test_a_directory_outside_cases_is_refused(tree, tmp_path):
    (tmp_path / "alpha").mkdir()
    with pytest.raises(upload.UploadError, match="not a case directory"):
        upload.plan([str(tmp_path / "alpha")], upload.load_map(tree / "case_map.yaml", tree), tree)


def test_a_case_missing_an_evidence_file_is_refused(tree):
    (tree / "alpha" / "k8s_release.txt").unlink()
    with pytest.raises(upload.UploadError, match="k8s_release.txt is missing"):
        upload.plan([str(tree / "alpha")], upload.load_map(tree / "case_map.yaml", tree), tree)


def test_a_file_that_is_not_utf8_is_refused(tree):
    (tree / "alpha" / "node_disk.txt").write_bytes(b"\xff\xfe binary")
    with pytest.raises(UnicodeDecodeError):
        upload.plan([str(tree / "alpha")], upload.load_map(tree / "case_map.yaml", tree), tree)


@pytest.mark.parametrize(
    "text, message",
    [
        ("- alpha\n", "must be a mapping"),
        (f"c1: {entry('alpha')}\n", "not a case number"),
        (f"C001: {entry('alpha')}\n", "not a case number"),
        (f"c001: {entry('gamma')}\n", "not a case directory"),
        (f"c001: {entry('../alpha')}\n", "not a case directory"),
        (f"c001: {entry('alpha')}\nc002: {entry('alpha')}\n", "two numbers"),
        ("c001: alpha\n", "exactly a case and an alert"),  # the A3 format, before alerts
        ("c001: {case: alpha}\n", "exactly a case and an alert"),
        ("c001: {case: alpha, alert: KubePodOOMKilled, note: x}\n", "exactly a case and an alert"),
        (f"c001: {entry('alpha', 'Kube Pod')}\n", "not an alert name"),
        ("c001: {case: alpha, alert: 7}\n", "not an alert name"),
    ],
)
def test_a_bad_map_is_refused(tree, text, message):
    (tree / "case_map.yaml").write_text(text, encoding="utf-8")
    with pytest.raises(upload.UploadError, match=message):
        upload.load_map(tree / "case_map.yaml", tree)


def test_refusal_exits_2_and_uploads_nothing(capsys):
    def no_session(**_):
        raise AssertionError("nothing may be uploaded")

    assert upload.main([str(upload.CASE_MAP)], session_factory=no_session) == 2
    assert "Refusing, nothing uploaded" in capsys.readouterr().err


# --- the upload with a fake session ---------------------------------------------------------------


class FakeS3:
    def __init__(self, existing=()):
        self.objects = {key: b"" for key in existing}
        self.calls = []

    def put_object(self, **kwargs):
        self.calls.append(("put_object", kwargs))
        self.objects[kwargs["Key"]] = kwargs["Body"]

    def get_paginator(self, name):
        assert name == "list_objects_v2"
        fake = self

        class Paginator:
            def paginate(self, **kwargs):
                fake.calls.append(("list_objects_v2", kwargs))
                keys = sorted(fake.objects)
                return [{"Contents": [{"Key": k} for k in keys[:2]]}, {"Contents": [{"Key": k} for k in keys[2:]]}, {}]

        return Paginator()


class FakeSession:
    def __init__(self, s3):
        self.s3 = s3
        self.clients = []

    def client(self, name, region_name=None):
        self.clients.append((name, region_name))
        if name == "sts":
            return type("Sts", (), {"get_caller_identity": lambda self: {"Account": ACCOUNT}})()
        assert name == "s3"
        return self.s3


def test_upload_puts_text_with_the_owner_check_then_lists_the_bucket(tree):
    s3 = FakeS3(existing=["live/" + "a" * 64 + ".txt"])
    session = FakeSession(s3)
    uploads = upload.plan([str(tree / "alpha")], upload.load_map(tree / "case_map.yaml", tree), tree)
    logged = []
    assert upload.upload(uploads, session, log=logged.append) == 0
    puts = [kw for name, kw in s3.calls if name == "put_object"]
    assert len(puts) == 5
    for kw in puts:
        assert kw["Bucket"] == BUCKET and kw["ExpectedBucketOwner"] == ACCOUNT
        assert kw["ContentType"] == "text/plain; charset=utf-8"
        assert kw["Body"] == (tree / "alpha" / kw["Key"].rsplit("/", 1)[1]).read_bytes()
    assert ("list_objects_v2", {"Bucket": BUCKET, "ExpectedBucketOwner": ACCOUNT}) in s3.calls
    assert ("sts", "eu-north-1") in session.clients and ("s3", "eu-north-1") in session.clients
    assert logged[-1] == "5 files uploaded; the bucket holds 6 keys, 0 outside cases/c<NNN>/<profile>.txt and live/<sha256>.txt"


@pytest.mark.parametrize("stray", ["cases/disk-01/node_disk.txt", "cases/c001/expected.json", "case_map.yaml", "live/x.txt"])
def test_a_stray_key_in_the_bucket_fails_the_check(tree, stray):
    s3 = FakeS3(existing=[stray])
    uploads = upload.plan([str(tree / "beta")], upload.load_map(tree / "case_map.yaml", tree), tree)
    logged = []
    assert upload.upload(uploads, FakeSession(s3), log=logged.append) == 1
    assert f"STRAY KEY in the evidence bucket: {stray}" in logged


def test_the_profile_comes_from_the_command_line_not_the_environment(monkeypatch):
    monkeypatch.setenv("AWS_PROFILE", "someone-else")
    seen = {}

    def factory(**kwargs):
        seen.update(kwargs)
        return FakeSession(FakeS3())

    assert upload.main([str(upload.CASES_DIR / "disk-01")], session_factory=factory) == 0
    assert seen == {"profile_name": "rl-apply"}

"""Upload case evidence to the evidence bucket (Phase A3, brief step 4). Owner only for a real
upload: it writes with rl-apply, which holds s3:PutObject on cases/* of the bucket.

    python tools/upload_evidence.py --dry-run --all                  # print the keys; no AWS
    python tools/upload_evidence.py --dry-run cases/disk-01          # one case
    python tools/upload_evidence.py --all                            # owner: upload as rl-apply

For each named case it uploads the five evidence files, and nothing else, as
cases/<number>/<profile>.txt. The number comes from cases/case_map.yaml. The map stays in Git and
never reaches the bucket, and no key holds a case name, so a tool call with source "case:c007"
tells the model nothing about the answer. An argument may be a case directory or one evidence file
<profile>.txt inside one; anything else (another file type, an unmapped directory, a file outside a
case) stops the script before anything is uploaded.

The text is uploaded as it is in the case. Redaction happens in the tool function before it
returns (decision S4), and the seeded fake secrets of ADR 0002 are there to test exactly that.

After an upload it lists the whole bucket and fails if any key is not cases/c<NNN>/<profile>.txt or
live/<sha256>.txt (the A3 checkpoint). The bucket is rl-evidence-<account>-<region>; the account comes
from the profile's caller identity, and every call names it as the expected bucket owner. The
profile comes from --profile (default rl-apply), never from the environment.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))  # run as a script: python tools/upload_evidence.py

from rl_common.evidence import PROFILES  # noqa: E402

CASES_DIR = REPO / "cases"
CASE_MAP = CASES_DIR / "case_map.yaml"
REGION = "eu-north-1"
DEFAULT_PROFILE = "rl-apply"
NUMBER = re.compile(r"c[0-9]{3}")
CASE_KEY = re.compile(rf"cases/c[0-9]{{3}}/({'|'.join(PROFILES)})\.txt")
LIVE_KEY = re.compile(r"live/[0-9a-f]{64}\.txt")
CONTENT_TYPE = "text/plain; charset=utf-8"


class UploadError(Exception):
    """Something named on the command line or in the map is not uploadable: nothing is uploaded."""


@dataclass(frozen=True)
class Upload:
    path: Path
    key: str


def load_map(path: Path = CASE_MAP, cases_dir: Path = CASES_DIR) -> dict[str, str]:
    """case directory name -> number. Refuses a map that is not one to one or names no real case."""
    import yaml  # only here: the rest of the script and its tests need no YAML parser

    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not raw:
        raise UploadError(f"{path.name}: expected a mapping of case numbers to case directories")
    by_case: dict[str, str] = {}
    for number, case in raw.items():
        if not isinstance(number, str) or not NUMBER.fullmatch(number):
            raise UploadError(f"{path.name}: {number!r} is not a case number like c001")
        if not isinstance(case, str) or "/" in case or "\\" in case or case.startswith(".") or not (Path(cases_dir) / case).is_dir():
            raise UploadError(f"{path.name}: {number} names {case!r}, which is not a case directory")
        if case in by_case:
            raise UploadError(f"{path.name}: {case} has two numbers, {by_case[case]} and {number}")
        by_case[case] = number
    return by_case


def plan(args: list[str], case_map: dict[str, str], cases_dir: Path = CASES_DIR) -> list[Upload]:
    """Resolve the arguments to (file, key) pairs, or raise before anything is uploaded."""
    cases_dir = Path(cases_dir).resolve()
    uploads: dict[str, Upload] = {}
    for arg in args:
        path = Path(arg).resolve()
        if path.is_dir():
            case, files, case_dir = path.name, [path / f"{profile}.txt" for profile in PROFILES], path
        elif path.is_file():
            if path.suffix != ".txt" or path.stem not in PROFILES:
                raise UploadError(f"{arg}: only the evidence files <profile>.txt are uploaded ({', '.join(PROFILES)})")
            case, files, case_dir = path.parent.name, [path], path.parent
        else:
            raise UploadError(f"{arg}: no such file or directory")
        if case_dir.parent != cases_dir:
            raise UploadError(f"{arg}: not a case directory in {cases_dir.name}/ or a file directly inside one")
        if case not in case_map:
            raise UploadError(f"{arg}: {case} has no number in {CASE_MAP.name}")
        for file in files:
            if not file.is_file():
                raise UploadError(f"{case}: {file.name} is missing")
            file.read_bytes().decode("utf-8")  # text only: a file that is not UTF-8 stops here
            key = f"cases/{case_map[case]}/{file.name}"
            if not CASE_KEY.fullmatch(key):
                raise UploadError(f"{key}: not a key of the form cases/c<NNN>/<profile>.txt")
            uploads[key] = Upload(file, key)
    if not uploads:
        raise UploadError("nothing named: give case directories, evidence files or --all")
    return [uploads[key] for key in sorted(uploads)]


def stray_keys(keys: list[str]) -> list[str]:
    """Keys that are neither case evidence nor live evidence."""
    return [k for k in keys if not (CASE_KEY.fullmatch(k) or LIVE_KEY.fullmatch(k))]


def upload(uploads: list[Upload], session, region: str = REGION, log=print) -> int:
    account = session.client("sts", region_name=region).get_caller_identity()["Account"]
    bucket = f"rl-evidence-{account}-{region}"
    s3 = session.client("s3", region_name=region)
    for item in uploads:
        s3.put_object(Bucket=bucket, Key=item.key, Body=item.path.read_bytes(), ContentType=CONTENT_TYPE,
                      ExpectedBucketOwner=account)
        log(f"uploaded {item.key}")
    keys = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, ExpectedBucketOwner=account):
        keys += [obj["Key"] for obj in page.get("Contents", [])]
    strays = stray_keys(keys)
    for key in strays:
        log(f"STRAY KEY in the evidence bucket: {key}")
    log(f"{len(uploads)} files uploaded; the bucket holds {len(keys)} keys, {len(strays)} outside cases/c<NNN>/<profile>.txt and live/<sha256>.txt")
    return 1 if strays else 0


def main(argv: list[str] | None = None, session_factory=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("paths", nargs="*", help="case directories or evidence files under cases/")
    parser.add_argument("--all", action="store_true", help="every case in cases/case_map.yaml")
    parser.add_argument("--dry-run", action="store_true", help="print the keys and stop; no AWS call")
    parser.add_argument("--profile", default=DEFAULT_PROFILE, help=f"AWS profile (default {DEFAULT_PROFILE})")
    args = parser.parse_args(argv)
    try:
        case_map = load_map()
        names = list(args.paths) + ([str(CASES_DIR / case) for case in sorted(case_map)] if args.all else [])
        uploads = plan(names, case_map)
    except UploadError as exc:
        print(f"Refusing, nothing uploaded: {exc}", file=sys.stderr)
        return 2
    if args.dry_run:
        for item in uploads:
            print(f"{item.key}  <-  {item.path.relative_to(REPO).as_posix()}")
        print(f"{len(uploads)} files; dry run, nothing uploaded")
        return 0
    if session_factory is None:
        import boto3  # only for a real upload

        session_factory = boto3.Session
    return upload(uploads, session_factory(profile_name=args.profile))


if __name__ == "__main__":
    sys.exit(main())

"""The pinned Terraform download (tools/terraform.sha256) is complete and agrees with .terraform-version.

tools/install_terraform.sh accepts a download only if its SHA-256 is listed there, for the runner's
architecture. GitHub-hosted runners are amd64; the arm64 runner of package.yml is covered too.
"""

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
LINE = re.compile(r"^([0-9a-f]{64})  (\S+)$")


def pins(name):
    entries = {}
    for line in (REPO / "tools" / name).read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            match = LINE.match(line)
            assert match, f"{name}: not '<sha256>  <file>': {line!r}"
            assert match.group(2) not in entries, f"{name}: {match.group(2)} listed twice"
            entries[match.group(2)] = match.group(1)
    return entries


def test_terraform_pins_match_terraform_version():
    version = (REPO / ".terraform-version").read_text(encoding="utf-8").strip()
    assert set(pins("terraform.sha256")) == {f"terraform_{version}_linux_amd64.zip",
                                             f"terraform_{version}_linux_arm64.zip"}


def test_the_comment_names_the_pinned_version():
    version = (REPO / ".terraform-version").read_text(encoding="utf-8").strip()
    assert f"terraform/{version}/terraform_{version}_SHA256SUMS" in (REPO / "tools" / "terraform.sha256").read_text(
        encoding="utf-8")


def test_the_setup_action_of_the_check_job_uses_the_same_version():
    version = (REPO / ".terraform-version").read_text(encoding="utf-8").strip()
    workflow = (REPO / ".github" / "workflows" / "terraform.yml").read_text(encoding="utf-8")
    assert f'terraform_version: "{version}"' in workflow


def test_the_shell_scripts_use_lf_line_endings():
    for name in ("install_terraform.sh", "oidc_env.sh"):
        assert b"\r" not in (REPO / "tools" / name).read_bytes(), name

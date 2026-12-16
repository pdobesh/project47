"""Render the Cedar policy templates the way Terraform's templatefile does (PLAN.md, decision C2).

The templates in this folder hold Cedar text and two placeholders, ${account_id} and ${gateway_arn};
there is no other template syntax in them, so a plain substitution renders them exactly as
templatefile does. infra/policy_engine.tf renders them with the real account and gateway ARNs;
this module renders them with the test account 111122223333 and fixed gateway ARNs, for the
golden files in gateway/tests/rendered/ and for the offline Cedar tests (Phase B4).

Both sides compare with the same golden files: infra/tests/policies.tftest.hcl (Terraform's render)
and gateway/tests/test_policies.py (this render). A difference between the two renderers fails one
of them; a change to a template changes its golden file in the same pull request.

    python -m gateway.policies.render --check    exit 1 if a golden file differs
    python -m gateway.policies.render --write    rewrite the golden files
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

TEMPLATES = Path(__file__).resolve().parent
RENDERED = TEMPLATES.parent / "tests" / "rendered"
SUFFIX = ".cedar.tftpl"

PLACEHOLDER = re.compile(r"\$\{([a-z_]+)\}")
PLACEHOLDERS = frozenset({"account_id", "gateway_arn"})

TEST_ACCOUNT = "111122223333"
TEST_GATEWAY_ARNS = {
    "cases": f"arn:aws:bedrock-agentcore:eu-north-1:{TEST_ACCOUNT}:gateway/rl-tools-cases-abcdefghij",
    "live": f"arn:aws:bedrock-agentcore:eu-north-1:{TEST_ACCOUNT}:gateway/rl-tools-live-klmnopqrst",
}


def policy_names() -> list[str]:
    """Every template's policy name, <target>_<tool>, sorted."""
    return sorted(path.name[: -len(SUFFIX)] for path in TEMPLATES.glob(f"*{SUFFIX}"))


def target_of(name: str) -> str:
    """The gateway target a policy belongs to: the part of its name before the first underscore."""
    return name.split("_", 1)[0]


def template(name: str) -> str:
    return (TEMPLATES / f"{name}{SUFFIX}").read_text(encoding="utf-8")


def render(name: str, *, account_id: str, gateway_arn: str) -> str:
    """The template with its placeholders filled. Refuses any template syntax templatefile would
    read differently: a directive (%{), an escaped interpolation ($${) or another placeholder."""
    text = template(name)
    if "%{" in text or "$${" in text:
        raise ValueError(f"{name}: template directives and escapes are not allowed")
    used = set(PLACEHOLDER.findall(text))
    if used != PLACEHOLDERS:
        raise ValueError(f"{name}: placeholders {sorted(used)}, expected {sorted(PLACEHOLDERS)}")
    values = {"account_id": account_id, "gateway_arn": gateway_arn}
    rendered = PLACEHOLDER.sub(lambda match: values[match.group(1)], text)
    if "${" in rendered:
        raise ValueError(f"{name}: an interpolation is left after rendering")
    return rendered


def render_for_tests(name: str) -> str:
    """The render the golden files hold: account 111122223333 and the fixed test gateway ARNs."""
    return render(name, account_id=TEST_ACCOUNT, gateway_arn=TEST_GATEWAY_ARNS[target_of(name)])


def golden_path(name: str) -> Path:
    return RENDERED / f"{name}.cedar"


def differences() -> list[str]:
    """Names whose golden file is missing, differs, or has no template."""
    names = policy_names()
    problems = [
        name for name in names
        if not golden_path(name).exists() or golden_path(name).read_text(encoding="utf-8") != render_for_tests(name)
    ]
    extra = sorted(path.name[: -len(".cedar")] for path in RENDERED.glob("*.cedar") if path.name[: -len(".cedar")] not in names)
    return problems + extra


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="exit 1 if a golden file differs")
    mode.add_argument("--write", action="store_true", help="rewrite the golden files")
    args = parser.parse_args(argv)

    if args.write:
        RENDERED.mkdir(parents=True, exist_ok=True)
        for name in policy_names():
            golden_path(name).write_text(render_for_tests(name), encoding="utf-8", newline="\n")
            print(f"wrote {golden_path(name).relative_to(TEMPLATES.parent.parent).as_posix()}")
        return 0

    problems = differences()
    for name in problems:
        print(f"differs: {name}")
    print(f"{len(policy_names())} policies, {len(problems)} differences")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())

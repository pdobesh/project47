"""Apply one root module of this repository. Owner only: Claude never runs this script.

    python tools/apply.py bootstrap              # as tf-admin: IAM roles of the lab
    python tools/apply.py infra                  # as rl-apply: buckets, Lambda, gateways, policies
    python tools/apply.py infra --plan-only      # stop after the summary

What it does, in order:
  1. Finds git and terraform on PATH only (never in the current directory or inside the repository).
  2. Checks that the checkout is main, clean, and equal to origin/main: only merged code is applied.
  3. Checks that Terraform matches .terraform-version and that the module has its backend.hcl.
  4. Refuses a module that could run code during init or plan: a provider other than hashicorp/aws in
     the lock file, a provisioner, or a module from a non-local source. `terraform plan` runs as the
     apply identity before you confirm anything, so this check and pull request review are the
     defence against malicious code, not the plan summary.
  5. Builds the module's Lambda packages with tools/package_lambda.py (infra: the cases and live functions),
     from this same checked checkout, so the zip that is applied is the merged code. The build runs
     without any AWS_* variable: it needs no AWS and never sees the apply profile.
     terraform init (backend from backend.hcl, lock file read-only) and plan into a plan file.
  6. Prints what the plan creates, changes, replaces and destroys. A plan that destroys or replaces
     anything is refused unless --allow-destroy is given.
  7. Asks you to type "apply", then applies exactly that plan file.
  8. Deletes the plan file whatever happens (it can hold values from the state).

The profile comes from --profile or from the module's default below, never from the environment, so
an AWS_PROFILE left over from another shell cannot choose the identity.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

MODULES = {
    "bootstrap": {"profile": "tf-admin", "outputs_after_apply": ["aws_config_snippet"], "packages": []},
    "infra": {"profile": "rl-apply", "outputs_after_apply": [], "packages": ["cases", "live"]},
}

PLAN_FILE = "tfplan"

ALLOWED_PROVIDERS = {"registry.terraform.io/hashicorp/aws"}
LOCK_PROVIDER = re.compile(r'^\s*provider\s+"([^"]+)"', re.MULTILINE)
PROVISIONER = re.compile(r'\bprovisioner\s+"')
MODULE_SOURCE = re.compile(r'\bmodule\s+"[^"]*"\s*\{[^}]*?\bsource\s*=\s*"([^"]*)"', re.DOTALL)


def find_tool(name: str) -> str:
    """An executable from PATH only: never from the current directory, never from inside this repository."""
    os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"  # Windows: do not search the current directory first
    found = shutil.which(name)
    if found is None:
        raise FileNotFoundError(f"{name} is not on PATH")
    resolved = Path(found).resolve()
    if resolved.is_relative_to(ROOT):
        raise PermissionError(f"refusing {resolved}: an executable inside the repository")
    return str(resolved)


def module_problems(module_dir: Path) -> list[str]:
    """Constructs that would run code or fetch code during init or plan. A tripwire, not a parser."""
    problems = []
    lock = module_dir / ".terraform.lock.hcl"
    if not lock.is_file():
        problems.append(".terraform.lock.hcl is missing")
    else:
        for provider in LOCK_PROVIDER.findall(lock.read_text(encoding="utf-8")):
            if provider not in ALLOWED_PROVIDERS:
                problems.append(f"provider {provider} in .terraform.lock.hcl is not allowed")
    for path in sorted(module_dir.rglob("*.tf")) + sorted(module_dir.rglob("*.tf.json")):
        if ".terraform" in path.relative_to(module_dir).parts:
            continue
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(module_dir).as_posix()
        if PROVISIONER.search(text):
            problems.append(f"{rel}: provisioner blocks are not allowed")
        for source in MODULE_SOURCE.findall(text):
            if not source.startswith(("./", "../")):
                problems.append(f"{rel}: module source {source!r} is not a local path")
    return problems


@dataclass
class PlanSummary:
    create: list[str] = field(default_factory=list)
    update: list[str] = field(default_factory=list)
    replace: list[str] = field(default_factory=list)
    delete: list[str] = field(default_factory=list)

    @property
    def has_changes(self) -> bool:
        return bool(self.create or self.update or self.replace or self.delete)

    @property
    def destroys_something(self) -> bool:
        return bool(self.replace or self.delete)


def summarize(plan: dict) -> PlanSummary:
    """Sort the resource changes of `terraform show -json <plan>` by what they do."""
    summary = PlanSummary()
    for change in plan.get("resource_changes", []):
        if change.get("mode") == "data":
            continue
        actions = change.get("change", {}).get("actions", [])
        address = change.get("address", "?")
        if actions in (["no-op"], ["read"], []):
            continue
        if actions == ["create"]:
            summary.create.append(address)
        elif actions == ["update"]:
            summary.update.append(address)
        elif actions == ["delete"]:
            summary.delete.append(address)
        elif sorted(actions) == ["create", "delete"]:
            summary.replace.append(address)
        else:
            # An action list this script does not know is treated as destructive: refuse, do not guess.
            summary.replace.append(f"{address} {actions}")
    return summary


def render(summary: PlanSummary) -> str:
    lines = [
        f"create {len(summary.create)}, update {len(summary.update)}, "
        f"replace {len(summary.replace)}, destroy {len(summary.delete)}"
    ]
    for label, addresses in (("+", summary.create), ("~", summary.update), ("-/+", summary.replace), ("-", summary.delete)):
        lines += [f"  {label} {a}" for a in addresses]
    return "\n".join(lines)


def refusal(summary: PlanSummary, allow_destroy: bool) -> str | None:
    """Why this plan must not be applied, or None."""
    if summary.destroys_something and not allow_destroy:
        return "The plan destroys or replaces resources. Read it, then run again with --allow-destroy if that is intended."
    return None


def package_commands(module: str) -> list[list[str]]:
    """The tools/package_lambda.py runs a module needs before its plan, with this script's Python."""
    script = str(ROOT / "tools" / "package_lambda.py")
    return [[sys.executable, script, function] for function in MODULES[module]["packages"]]


def package_env(env: dict[str, str]) -> dict[str, str]:
    """The environment of the package build: no AWS_* variable, so no profile and no credentials.
    The build needs no AWS, and repository Python should not run with the apply identity at hand."""
    return {key: value for key, value in env.items() if not key.upper().startswith("AWS_")}


def run(cmd: list[str], cwd: Path, env: dict[str, str], capture: bool = False) -> subprocess.CompletedProcess:
    print("$ " + " ".join(cmd), flush=True)
    return subprocess.run(cmd, cwd=cwd, env=env, check=True, text=True, encoding="utf-8", capture_output=capture)


def git_problem(git: str) -> str | None:
    """None if the checkout is main, clean and equal to origin/main."""

    def out(*args: str) -> str:
        return subprocess.run([git, *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout.strip()

    try:
        branch = out("rev-parse", "--abbrev-ref", "HEAD")
        if branch != "main":
            return f"the checkout is on '{branch}', not main"
        if out("status", "--porcelain"):
            return "the working tree has uncommitted changes"
        subprocess.run([git, "fetch", "--quiet", "origin", "main"], cwd=ROOT, check=True)
        if out("rev-parse", "HEAD") != out("rev-parse", "origin/main"):
            return "main is not equal to origin/main (pull first, or merge your pull request)"
    except subprocess.CalledProcessError as exc:
        return f"git failed: {exc}"
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("module", choices=sorted(MODULES))
    parser.add_argument("--profile", help="AWS profile (default: tf-admin for bootstrap, rl-apply for infra)")
    parser.add_argument("--allow-destroy", action="store_true", help="accept a plan that destroys or replaces resources")
    parser.add_argument("--plan-only", action="store_true", help="stop after printing the plan summary")
    parser.add_argument("--skip-git-check", action="store_true", help="apply a checkout that is not a clean origin/main")
    args = parser.parse_args(argv)

    module_dir = ROOT / args.module
    profile = args.profile or MODULES[args.module]["profile"]

    try:
        git = find_tool("git")
        terraform = find_tool("terraform")
    except (FileNotFoundError, PermissionError) as exc:
        print(exc, file=sys.stderr)
        return 2

    # The git check comes before the first run of terraform, so nothing from an unmerged branch runs.
    problem = git_problem(git)
    if problem and not args.skip_git_check:
        print(f"Refusing: {problem}. Only merged code is applied (--skip-git-check overrides).", file=sys.stderr)
        return 2
    if problem:
        print(f"WARNING: {problem}. Applying anyway because of --skip-git-check.", file=sys.stderr)

    problems = module_problems(module_dir)
    if problems:
        print("Refusing: the module could run or fetch code during init or plan:", file=sys.stderr)
        for line in problems:
            print(f"  {line}", file=sys.stderr)
        return 2

    wanted = (ROOT / ".terraform-version").read_text(encoding="utf-8").strip()
    version = json.loads(subprocess.run([terraform, "version", "-json"], check=True, capture_output=True, text=True).stdout)
    if version.get("terraform_version") != wanted:
        print(f"Terraform {version.get('terraform_version')} found, .terraform-version wants {wanted}", file=sys.stderr)
        return 2
    if not (module_dir / "backend.hcl").is_file():
        print(f"{args.module}/backend.hcl is missing: copy backend.hcl.example and fill it in", file=sys.stderr)
        return 2

    env = dict(os.environ)
    env["AWS_PROFILE"] = profile
    env.pop("AWS_ACCESS_KEY_ID", None)
    env.pop("AWS_SECRET_ACCESS_KEY", None)
    env.pop("AWS_SESSION_TOKEN", None)
    env["TF_IN_AUTOMATION"] = "1"
    print(f"Module {args.module}, profile {profile}")

    plan_path = module_dir / PLAN_FILE
    try:
        for command in package_commands(args.module):
            run(command, ROOT, package_env(env))
        run([terraform, "init", "-input=false", "-reconfigure", "-backend-config=backend.hcl", "-lockfile=readonly"], module_dir, env)
        run([terraform, "plan", "-input=false", f"-out={PLAN_FILE}"], module_dir, env)
        shown = run([terraform, "show", "-json", PLAN_FILE], module_dir, env, capture=True)
        summary = summarize(json.loads(shown.stdout))
        print()
        print(render(summary))
        if not summary.has_changes:
            print("Nothing to apply.")
            return 0
        reason = refusal(summary, args.allow_destroy)
        if reason:
            print(f"Refusing: {reason}", file=sys.stderr)
            return 1
        if args.plan_only:
            return 0
        answer = input(f"\nType 'apply' to apply this plan to {args.module} as {profile}: ").strip()
        if answer != "apply":
            print("Not applied.")
            return 1
        run([terraform, "apply", "-input=false", PLAN_FILE], module_dir, env)
        for name in MODULES[args.module]["outputs_after_apply"]:
            print()
            run([terraform, "output", "-raw", name], module_dir, env)
            print()
    except subprocess.CalledProcessError as exc:
        print(f"Stopped: {exc}", file=sys.stderr)
        return 1
    finally:
        plan_path.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Enforce the workflow rules of this repository (PLAN.md, decisions D1 and D4 and section 5). Run by python.yml.

    python tools/check_workflows.py            # all files in .github/workflows/
    python tools/check_workflows.py FILE ...   # selected files

Exit code 1 if any rule is broken. The rules that matter most:
- every workflow is a `.yml` file listed in WORKFLOWS: its `name:` equals its file name, and it uses
  only the triggers listed there (never `pull_request_target`); `push` is limited to `main`;
- every action is one of the reviewed actions in PINNED_ACTIONS, pinned by commit SHA; a job may call
  only a reusable workflow of this repository, without passing secrets;
- the workflow's default `permissions` are exactly `contents: read`; a job writes only the scopes
  listed in JOB_WRITES;
- `id-token: write` appears only at job level, and only in the jobs listed in JOB_ROLES (`plan`,
  `apply`, `publish`). Such a job assumes its OIDC role only through `tools/oidc_env.sh <role>`, on
  `ubuntu-24.04`, and only the role listed for it. `apply` and `publish` run on `main` in
  `environment: prod`; `plan` declares no environment (the subject of its token would change) and, on
  pull requests, skips forks;
- a job with AWS access runs only `actions/checkout` and `actions/setup-python` with plain options, no
  container or services; it downloads and installs nothing, runs no inline interpreters, never traces
  the shell or dumps its environment, and sends the output of `terraform` and `aws` either through a
  reviewed `tools/*.py` script or, with stderr, to a file that is not a public sink (job summary,
  outputs, stdout); `plan` and `apply` of `terraform.yml` share `concurrency: terraform-agent` without
  cancelling;
- no AWS credential and no repository variable anywhere (GitHub holds no AWS credential, D1, D4); the
  secrets a workflow may name are listed in SECRETS: `ACCOUNT_ID` (and the GitHub token) in
  `terraform.yml` and `release.yml`, none in `agent.yml`, `package.yml` and `python.yml`; `ACCOUNT_ID`
  only in jobs with AWS access;
- scripts expand only a few fixed `${{ }}` values; everything else goes through `env:`.

This is a text check that guards against mistakes, not a sandbox: deliberate obfuscation gets
through, and a pull request can change this file too (on pull requests python.yml therefore also runs
the version of the base branch). The real controls are the role trust policies in bootstrap/, the
environment `prod` with its reviewer, the GitHub settings and the owner's review. Not checked here:
a shell variable that holds captured output and is printed later (files are checked: `cat` and the
like only through `tools/mask.py`), the scripts in `tools/`, and that the apply job applies the
reviewed plan file and checks its hash (PLAN.md decision D5; code review and the evidence of B1).
PyYAML and the standard library only.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[1]
WORKFLOW_DIR = REPO / ".github" / "workflows"

# Workflow name (= file name without .yml) -> triggers it may use. `release` does not exist yet
# (Session B writes it); listing it here lets that pull request change only the workflow.
WORKFLOWS = {
    "agent": {"pull_request", "push"},
    "package": {"workflow_call"},
    "python": {"pull_request", "push"},
    "terraform": {"pull_request", "push"},
    "release": {"push", "workflow_dispatch"},
}
# Every workflow that has a `push` trigger runs it on `main` only (paths are allowed besides).
PUSH_BRANCHES = ["main"]
# Reviewed actions and the commit SHAs that may be used. A new action or a new version is added here
# first, in its own pull request (the base branch's checker must accept it).
PINNED_ACTIONS = {
    "actions/download-artifact": {"9000827ccba6bdab643e8b6fd33ac0654aef8333"},  # v8.0.2
    "actions/checkout": {"3d3c42e5aac5ba805825da76410c181273ba90b1"},  # v7.0.1
    "actions/setup-python": {"6d4fd22b20465ccc0f7354476588e8df7c9ca0e0"},  # v7.1.0
    "actions/upload-artifact": {"cf430e030ddbb5b0abf93d22962f4752f3646cd9"},  # v7.0.2
    "hashicorp/setup-terraform": {"dfe3c3f87815947d99a8997f908cb6525fc44e9e"},  # v4.0.1
}
# Actions a job with AWS access may use, and the options they may get there (PLAN.md decision D4).
AWS_JOB_ACTIONS = {
    "actions/checkout": {"persist-credentials", "fetch-depth"},
    "actions/setup-python": {"python-version", "python-version-file"},
    # The zip of package.yml, called as a reusable workflow, is an artifact of the same run. `name` and
    # `path` only: no `run-id`, `repository` or `github-token`, so nothing from another run or repository.
    "actions/download-artifact": {"name", "path"},
}

# (workflow, job id) -> OIDC roles the job may assume. These are the only jobs that may hold
# `id-token: write`. Keep in step with the trust statements in bootstrap/roles.tf.
PLAN_ROLE = "rl-ci-agent-plan"
DEPLOY_ROLE = "rl-ci-agent-deploy"
JOB_ROLES = {
    ("terraform", "plan"): {PLAN_ROLE},
    ("terraform", "apply"): {DEPLOY_ROLE},
    ("release", "publish"): {DEPLOY_ROLE},
}
DEPLOY_ENVIRONMENT = "prod"
OIDC_RUNNER = "ubuntu-24.04"
OIDC_ENV = re.compile(r"tools/oidc_env\.sh\b(?:[ \t]+([A-Za-z0-9_-]+)(?=\s|$))?")
FORK_GUARD = "github.event.pull_request.head.repo.full_name == github.repository"
# The one `||` a plan job's guard may have: it lets the same job run on `push` too.
NOT_A_PULL_REQUEST = "github.event_name != 'pull_request' ||"
MAIN_GUARD = "github.ref == 'refs/heads/main'"
# The plan and apply jobs of terraform.yml queue behind each other on the one state (PLAN.md section 5).
TERRAFORM_CONCURRENCY = {"group": "terraform-agent", "cancel-in-progress": False}
CONCURRENT_JOBS = {("terraform", "plan"), ("terraform", "apply")}

# (workflow, job id) -> permission scopes besides `contents: read` that the job may write.
# `id-token: write` has its own rule (JOB_ROLES).
JOB_WRITES = {("terraform", "plan"): {"pull-requests"}}

USES = re.compile(r"^([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)(/[^@\s]+)?@([0-9a-f]{40})$")
LOCAL_WORKFLOW = re.compile(r"^\./\.github/workflows/([A-Za-z0-9_-]+)\.yml$")
# GitHub holds no AWS credential; AWS access exists only through the OIDC roles (D1).
AWS_CREDENTIAL = re.compile(
    r"aws-actions/|secrets\.AWS_|vars\.AWS_|AWS_ACCESS_KEY_ID|AWS_SECRET_ACCESS_KEY|AWS_SESSION_TOKEN|AWS_PROFILE"
)
# No repository or organisation variable at all (D4).
VARS_REF = re.compile(r"\bvars\s*(\.|\[)")
# Secrets a workflow may name. GITHUB_TOKEN is not a credential of the owner's: the plan comment and the
# release pull request use it. A workflow not listed here may name no secret at all.
SECRETS = {
    "terraform": {"GITHUB_TOKEN", "ACCOUNT_ID"},
    "release": {"GITHUB_TOKEN", "ACCOUNT_ID"},
}
EXPRESSION = re.compile(r"\$\{\{(.*?)\}\}", re.DOTALL)
SECRET_NAME = re.compile(r"\bsecrets\s*\.\s*([A-Za-z0-9_]+)")
SECRET_WHOLE = re.compile(r"\bsecrets\b(?!\s*\.)")
ACCOUNT_ID_REF = re.compile(r"secrets\s*\.\s*ACCOUNT_ID")
# The only expressions a script may expand: values that nobody outside the owner can set.
SAFE_IN_SCRIPT = re.compile(
    r"^\s*(github\.(sha|run_id|run_attempt|run_number|repository|repository_id|event_name|workflow|job)"
    r"|runner\.(temp|os|arch))\s*$"
)
PIP_INSTALL = re.compile(r"\bpip3?\s+install\b")
PIPE_TO_SHELL = re.compile(r"\b(curl|wget)\b[^\n|]*\|\s*(sudo\s+)?(ba|z|da)?sh\b|<\(\s*(curl|wget)\b")
DESTRUCTIVE = re.compile(r"\bterraform\b[^\n]*(\bdestroy\b|-auto-approve\b)|\bterraform\s+state\s+(rm|mv|push)\b")
# Only in jobs with AWS access:
FORBIDDEN_IN_AWS_JOB = re.compile(
    r"\b(curl|wget|npm|npx|yarn|pnpm|pip|pip3|pipx|uv|conda|apt|apt-get|dpkg|snap|brew|docker|podman"
    r"|ssh|scp|nc|eval|gh|urllib)\b|\bgo\s+install\b|\bgit\s+(clone|fetch|pull|submodule|remote)\b"
    r"|/dev/tcp|\b(ba)?sh\s+-c\b|\bpython3?\s+-c\b"
)
TOKEN_LEAK = re.compile(
    r"ACTIONS_ID_TOKEN_REQUEST|getIDToken|AWS_WEB_IDENTITY_TOKEN_FILE|GITHUB_ENV|/proc/|\benviron\b"
    r"|\bprintenv\b|\bcompgen\b|\bbase64\b|\bxxd\b|\b(export|declare)\s+-p\b|^\s*(env|set|export)\s*($|[|>;])",
    re.MULTILINE,
)
TRACE = re.compile(r"\b(set|bash|sh)\b[^\n;|&]*\s-[A-Za-z]*x|xtrace|SHELLOPTS|BASH_ENV|BASH_XTRACEFD|\bPS4\b|TF_LOG")
TRACE_SHELL = re.compile(r"(^|\s)-[A-Za-z]*x|xtrace")
TOOL_CALL = re.compile(r"(^|[\s;&|(`'\"/])(terraform|aws)['\"]?(\s|$)")
HARMLESS_TOOL_CALL = re.compile(r"\bterraform\s+(fmt|version)\b")
INIT = re.compile(r"\bterraform\b[^\n]*\binit\b")
TO_FILE = re.compile(r"(?<![0-9&>])>{1,2}\s*\"?([^&\s\"]+)|&>\s*\"?([^\s\"]+)")
STDERR_CAPTURED = re.compile(r"2>&1|&>")
PUBLIC_SINK = re.compile(r"GITHUB_STEP_SUMMARY|GITHUB_OUTPUT|GITHUB_ENV|GITHUB_STATE|/dev/(std|tty|fd)")
TO_REVIEWED_SCRIPT = re.compile(r"\|\s*python3?\s+tools/[A-Za-z0-9_]+\.py\b")
CAPTURED = re.compile(r"=\$\(\s*(terraform|aws)\b")
SHOW_FILE = re.compile(r"(^|[\s|;&(])(cat|head|tail|tee|less|more)\b")
# In a job with AWS access the GitHub token goes only to the one command that posts masked text.
GITHUB_TOKEN_REF = re.compile(r"\bsecrets\s*\.\s*GITHUB_TOKEN\b|\bgithub\s*\.\s*token\b")
TOKEN_STEP = re.compile(r"^\s*python3?\s+tools/pr_comment\.py(\s|$)")


class _UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader that refuses duplicate keys (PyYAML would silently keep the last one)."""


def _construct_mapping(loader, node, deep=False):
    keys = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in keys:
            raise yaml.constructor.ConstructorError(None, None, f"duplicate key {key!r}", key_node.start_mark)
        keys.add(key)
    return yaml.SafeLoader.construct_mapping(loader, node, deep)


_UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)


def _triggers(workflow: dict):
    # YAML 1.1 reads the key `on` as the boolean True.
    return workflow.get("on", workflow.get(True))


def _trigger_names(on) -> set[str]:
    if isinstance(on, str):
        return {on}
    if isinstance(on, (list, dict)):
        return {str(t) for t in on}
    return set()


def _labels(runs_on) -> list[str]:
    if isinstance(runs_on, str):
        return [runs_on]
    if isinstance(runs_on, list):
        return [str(x) for x in runs_on]
    if isinstance(runs_on, dict):
        labels = runs_on.get("labels", [])
        labels = [labels] if isinstance(labels, str) else list(labels)
        return [str(x) for x in labels] + ([str(runs_on["group"])] if "group" in runs_on else [])
    return []


def _has_id_token_write(permissions) -> bool:
    if permissions == "write-all":
        return True
    return isinstance(permissions, dict) and permissions.get("id-token") == "write"


def _write_scopes(permissions) -> set[str]:
    if permissions == "write-all":
        return {"*"}
    if isinstance(permissions, dict):
        return {str(k) for k, v in permissions.items() if v == "write"}
    return set()


def _environment_name(job: dict):
    env = job.get("environment")
    if isinstance(env, dict):
        return env.get("name")
    return env


def _concurrency(job: dict) -> dict:
    """Group and cancel-in-progress of a job's `concurrency:` (a string means the group alone)."""
    value = job.get("concurrency")
    if isinstance(value, str):
        return {"group": value, "cancel-in-progress": False}
    if isinstance(value, dict):
        return {"group": value.get("group"), "cancel-in-progress": value.get("cancel-in-progress", False)}
    return {}


def _scripts(step: dict) -> list[str]:
    scripts = [str(step["run"])] if "run" in step else []
    if isinstance(step.get("with"), dict) and "script" in step["with"]:
        scripts.append(str(step["with"]["script"]))
    return scripts


def _shells(workflow: dict, job: dict, step: dict) -> list[str]:
    shells = [str(step.get("shell", ""))]
    for owner in (workflow, job):
        defaults = owner.get("defaults")
        if isinstance(defaults, dict) and isinstance(defaults.get("run"), dict):
            shells.append(str(defaults["run"].get("shell", "")))
    return shells


def _commands(script: str) -> list[str]:
    """Shell commands of a script: continuations (`\\` and a trailing `|`) joined, comments dropped,
    split at `;`, `&&` and `||`."""
    joined = re.sub(r"\\\n\s*", " ", script)
    joined = re.sub(r"\|[ \t]*\n\s*", "| ", joined)
    commands = []
    for line in joined.splitlines():
        line = re.sub(r"(^|\s)#.*$", "", line)
        commands += [c for c in re.split(r";|&&|\|\|", line) if c.strip()]
    return commands


def _condition(guard) -> str:
    """A job `if:` on one line, without the `${{ }}` wrapper."""
    guard = " ".join(str(guard).split())
    return re.sub(r"^\$\{\{\s*(.*?)\s*\}\}$", r"\1", guard)


def _fork_guarded(guard) -> bool:
    """True if a job `if:` keeps pull requests from forks out: the fork guard, optionally after
    `github.event_name != 'pull_request' ||`, and no other `||`."""
    guard = _condition(guard)
    if guard.startswith(NOT_A_PULL_REQUEST):
        guard = guard[len(NOT_A_PULL_REQUEST):]
    return FORK_GUARD in guard and "||" not in guard and "(" not in guard


def _main_guarded(guard) -> bool:
    """True if a job `if:` runs the job on `main` only: one `&&` part is exactly the ref check, and
    there is no `||` and no parenthesis."""
    guard = _condition(guard)
    if "||" in guard or "(" in guard:
        return False
    return MAIN_GUARD in [part.strip() for part in guard.split("&&")]


def _unmasked_output(command: str) -> str | None:
    """Why the output of `terraform` or `aws` in this command, or a file shown by it, may reach a
    public place, or None."""
    if SHOW_FILE.search(command) and not TO_REVIEWED_SCRIPT.search(command):
        targets = [a or b for a, b in TO_FILE.findall(command)]
        if not targets or any(PUBLIC_SINK.search(t) for t in targets):
            return "a file shown in the log may hold raw Terraform or AWS output: pipe it through tools/mask.py"
    if not TOOL_CALL.search(command) or HARMLESS_TOOL_CALL.search(command) or CAPTURED.search(command):
        return None
    if TO_REVIEWED_SCRIPT.search(command):
        return None
    targets = [a or b for a, b in TO_FILE.findall(command)]
    if not targets:
        return "send the output of `terraform` and `aws` to a file or through tools/mask.py"
    if any(PUBLIC_SINK.search(t) for t in targets):
        return "the job summary, outputs and stdout are public: write to a file and publish only mask.py output"
    if not STDERR_CAPTURED.search(command):
        return "send stderr to the file too (`2>&1`)"
    return None


def check_workflow(name: str, text: str) -> list[str]:
    """Return the list of broken rules for one workflow file."""
    problems: list[str] = []

    def bad(where: str, what: str) -> None:
        problems.append(f"{name}: {where}: {what}")

    if Path(name).suffix != ".yml":
        bad("file", "workflow files use the `.yml` extension")
    try:
        workflow = yaml.load(text, Loader=_UniqueKeyLoader)  # noqa: S506 - a SafeLoader subclass
    except yaml.YAMLError as exc:
        return problems + [f"{name}: not valid YAML: {exc}"]
    if not isinstance(workflow, dict):
        return problems + [f"{name}: not a workflow"]

    wf_name = workflow.get("name")
    if wf_name not in WORKFLOWS:
        bad("name", f"unknown workflow {wf_name!r}: add it to WORKFLOWS in tools/check_workflows.py first")
    elif Path(name).stem != wf_name:
        bad("name", f"`name: {wf_name}` must match the file name ({wf_name}.yml)")
    on = _triggers(workflow)
    triggers = _trigger_names(on)
    for trigger in sorted(triggers - WORKFLOWS.get(wf_name, set())):
        bad("on", f"trigger `{trigger}` is not allowed in workflow {wf_name!r}")
    if "push" in triggers:
        push = on.get("push") if isinstance(on, dict) else None
        branches = push.get("branches") if isinstance(push, dict) else None
        if branches != PUSH_BRANCHES:
            bad("on", f"`push` must be limited to `branches: {PUSH_BRANCHES}`")
    if isinstance(on, dict) and isinstance(on.get("workflow_call"), dict) and "secrets" in on["workflow_call"]:
        bad("on", "a reusable workflow takes no secrets")

    # Comments are gone after parsing: the rules below read what the workflow does, not what it says.
    body = yaml.safe_dump(workflow, width=10**9)
    if AWS_CREDENTIAL.search(body):
        bad("file", "AWS credentials or credential actions are not allowed: GitHub holds no AWS credential")
    if VARS_REF.search(body):
        bad("file", "no repository or organisation variables (`vars.*`): inputs are committed files")
    expressions = EXPRESSION.findall(body)
    allowed_secrets = SECRETS.get(wf_name, set())
    for secret in sorted({s for e in expressions for s in SECRET_NAME.findall(e)} - allowed_secrets):
        listed = ", ".join(sorted(allowed_secrets)) or "none"
        bad("file", f"secret `{secret}`: the secrets that workflow {wf_name!r} may name are: {listed}")
    if any(SECRET_WHOLE.search(e) for e in expressions) or re.search(r"secrets:\s*inherit", body):
        bad("file", "secrets as a whole (`secrets[...]`, `toJSON(secrets)`, `inherit`) are not allowed")
    if "secrets" in str(workflow.get("env", "")):
        bad("env", "no secrets in workflow-level `env:`; pass them to the one step that needs them")

    if workflow.get("permissions") != {"contents": "read"}:
        bad("permissions", "top-level `permissions` must be exactly `contents: read`; a job asks for more at job level")

    jobs = workflow.get("jobs")
    if not isinstance(jobs, dict) or not jobs:
        bad("jobs", "no jobs")
        return problems

    for job_id, job in jobs.items():
        where = f"job {job_id}"
        if not isinstance(job, dict):
            bad(where, "not a mapping")
            continue
        key = (wf_name, job_id)

        job_permissions = job.get("permissions")
        id_token = _has_id_token_write(job_permissions)
        for scope in sorted(_write_scopes(job_permissions) - JOB_WRITES.get(key, set()) - {"id-token"}):
            bad(where, f"write access to `{scope}` is not allowed in job {job_id!r} of workflow {wf_name!r}")

        if "uses" in job:
            uses = str(job["uses"])
            called = LOCAL_WORKFLOW.match(uses)
            if not called or "workflow_call" not in WORKFLOWS.get(called.group(1), set()):
                bad(where, f"`{uses}`: a job may call only a reusable workflow of this repository "
                           "(`./.github/workflows/<name>.yml`, listed in WORKFLOWS with `workflow_call`)")
            if "secrets" in job:
                bad(where, "a job that calls a reusable workflow passes it no secrets")
            if id_token:
                bad(where, "`id-token: write` is not allowed in a job that calls a reusable workflow")
            continue

        if "timeout-minutes" not in job:
            bad(where, "`timeout-minutes` is required")

        labels = _labels(job.get("runs-on"))
        if not labels:
            bad(where, "`runs-on` is missing or not a plain value")
        if "${{" in str(job.get("runs-on")):
            bad(where, "`runs-on` must be a literal label, not an expression")
        if any(label == "self-hosted" for label in labels):
            bad(where, "`self-hosted` runners are not allowed")

        steps = [s for s in (job.get("steps") or []) if isinstance(s, dict)]

        # OIDC: which roles does this job assume?
        roles: set[str] = set()
        for step in steps:
            for script in _scripts(step):
                for match in OIDC_ENV.finditer(script):
                    if match.group(1):
                        roles.add(match.group(1))
                    else:
                        bad(where, "call `tools/oidc_env.sh` with a literal role name")
        has_aws = id_token or bool(roles)
        if has_aws:
            allowed_roles = JOB_ROLES.get(key)
            if allowed_roles is None:
                listed = ", ".join(f"{w}.yml: {j}" for w, j in sorted(JOB_ROLES))
                bad(where, f"job {job_id!r} of workflow {wf_name!r} may not assume an OIDC role or hold "
                           f"`id-token: write` (only {listed})")
            else:
                for role in sorted(roles - allowed_roles):
                    bad(where, f"job {job_id!r} of workflow {wf_name!r} may not assume {role}")
            if id_token and not roles:
                bad(where, "`id-token: write` without `tools/oidc_env.sh`: give the token only to jobs that "
                           "assume a role")
            if roles and not id_token:
                bad(where, "`tools/oidc_env.sh` needs `id-token: write` in the job's `permissions`")
            if labels != [OIDC_RUNNER]:
                bad(where, f"jobs that assume an OIDC role run on `{OIDC_RUNNER}` only")
            if DEPLOY_ROLE in roles:
                if _environment_name(job) != DEPLOY_ENVIRONMENT:
                    bad(where, f"a job that assumes {DEPLOY_ROLE} must declare `environment: {DEPLOY_ENVIRONMENT}`")
                if not _main_guarded(job.get("if", "")):
                    bad(where, f"a job that assumes {DEPLOY_ROLE} needs `if: {MAIN_GUARD}` (joined with `&&` "
                               "only: no `||`, no parentheses)")
            if PLAN_ROLE in roles:
                if "environment" in job:
                    bad(where, f"a job that assumes {PLAN_ROLE} declares no environment: the subject of its "
                               "token would no longer match the trust")
                if "pull_request" in triggers and not _fork_guarded(job.get("if", "")):
                    bad(where, f"a job that assumes {PLAN_ROLE} on `pull_request` needs `if: {FORK_GUARD}`, "
                               f"optionally after `{NOT_A_PULL_REQUEST}` (no other `||`, no parentheses)")
            for field in ("container", "services"):
                if field in job:
                    bad(where, f"`{field}:` is not allowed in a job with AWS access")
            job_text = yaml.safe_dump(job, width=10**9)
            if TRACE.search(job_text) or TRACE.search(str(workflow.get("env", ""))):
                bad(where, "no shell tracing or Terraform debug logs (`set -x`, `xtrace`, `SHELLOPTS`, "
                           "`BASH_ENV`, `PS4`, `TF_LOG`) in a job with AWS access")
            job_env = str(job.get("env", ""))
            if SECRET_NAME.search(job_env) or GITHUB_TOKEN_REF.search(job_env):
                bad(where, "in a job with AWS access, a secret goes into the `env:` of the step that needs it, "
                           "not into the job's `env:`")
        elif ACCOUNT_ID_REF.search(yaml.safe_dump(job, width=10**9)):
            bad(where, "`ACCOUNT_ID` belongs only in jobs with AWS access")

        if key in CONCURRENT_JOBS and _concurrency(job) != TERRAFORM_CONCURRENCY:
            bad(where, f"job {job_id!r} must declare `concurrency: group: {TERRAFORM_CONCURRENCY['group']}` with "
                       "`cancel-in-progress: false`, so two runs never race on the state")

        for index, step in enumerate(steps):
            step_where = f"{where}, step {step.get('name') or index + 1}"
            if has_aws and any(TRACE_SHELL.search(s) for s in _shells(workflow, job, step)):
                bad(step_where, "no shell tracing (`-x`, `xtrace`) in a job with AWS access")
            if has_aws and GITHUB_TOKEN_REF.search(str(step.get("env", ""))):
                commands = _commands(str(step.get("run", "")))
                if len(commands) != 1 or "|" in commands[0] or not TOKEN_STEP.match(commands[0]):
                    bad(step_where, "in a job with AWS access, the GitHub token goes only to a step whose one "
                                    "command is `python tools/pr_comment.py`")
            for script in _scripts(step):
                for expression in EXPRESSION.findall(script):
                    if SECRET_NAME.search(expression):
                        bad(step_where, "a secret inside a script: pass it through `env:`")
                    elif not SAFE_IN_SCRIPT.match(expression):
                        bad(step_where, f"`${{{{{expression.strip()[:40]}}}}}` inside a script: pass it through "
                                        "`env:`")
                if PIP_INSTALL.search(script) and "--require-hashes" not in script:
                    bad(step_where, "`pip install` needs `--require-hashes`")
                if PIPE_TO_SHELL.search(script):
                    bad(step_where, "downloaded code run by a shell; download, check the hash, then run")
                if DESTRUCTIVE.search(script):
                    bad(step_where, "no `terraform destroy`, `-auto-approve` or state surgery in a workflow: "
                                    "apply the reviewed plan file")
                if not has_aws:
                    continue
                if FORBIDDEN_IN_AWS_JOB.search(script):
                    bad(step_where, "no downloads, installs, `gh`, `eval` or inline interpreters in a job with "
                                    "AWS access: use a reviewed script in tools/")
                if TOKEN_LEAK.search(script):
                    bad(step_where, "this reads or prints the ID token, the environment or an encoding of them: "
                                    "only tools/oidc_env.sh handles the token")
                for command in _commands(script):
                    if INIT.search(command) and "-lockfile=readonly" not in command:
                        bad(step_where, "`terraform init` needs `-lockfile=readonly`")
                    reason = _unmasked_output(command)
                    if reason:
                        bad(step_where, f"{reason}: {command.strip()[:60]}")
            if "uses" not in step:
                continue
            uses = str(step["uses"])
            match = USES.match(uses)
            if not match:
                bad(step_where, f"`{uses}` must be pinned to a full commit SHA (no local or docker actions)")
                continue
            action, _, sha = match.groups()
            if sha not in PINNED_ACTIONS.get(action, set()):
                bad(step_where, f"`{uses}` is not a reviewed action version: add it to PINNED_ACTIONS first")
            options = step.get("with") or {}
            if has_aws:
                if action not in AWS_JOB_ACTIONS:
                    bad(step_where, f"`{action}`: jobs with AWS access use only {', '.join(sorted(AWS_JOB_ACTIONS))}")
                elif not isinstance(options, dict) or set(options) - AWS_JOB_ACTIONS[action]:
                    bad(step_where, f"`{action}` in a job with AWS access takes only "
                                    f"{', '.join(sorted(AWS_JOB_ACTIONS[action]))}")
            if action == "actions/checkout":
                if not isinstance(options, dict) or options.get("persist-credentials") is not False:
                    bad(step_where, "`actions/checkout` needs `persist-credentials: false`")

    return problems


def main(argv: list[str]) -> int:
    paths = [Path(p) for p in argv] or sorted(p for p in WORKFLOW_DIR.glob("*") if p.is_file())
    problems: list[str] = []
    for path in paths:
        problems += check_workflow(path.name, path.read_text(encoding="utf-8"))
    for problem in problems:
        print(problem)
    if problems:
        print(f"check_workflows: {len(problems)} problem(s) in {len(paths)} workflow(s)")
        return 1
    print(f"check_workflows: {len(paths)} workflow(s) OK")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

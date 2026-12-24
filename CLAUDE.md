# project47

Learning project "Brief 7: Live triage agent on AgentCore Runtime". The plan, phases and decisions
are in PLAN.md. The tree started as a copy of `pdobesh/project46` (Brief 6) at `6a35da8`. Brief 6
is finished and `project46` is archived. Since the state move of PLAN.md decision D7, the states of
`bootstrap/` and `infra/` live under `project47/`; `infra/` is applied from this repository.
**`bootstrap/` is not applied from here** until Brief 7 is moved to `project48`: the state is shared,
this copy lacks the roles of Brief 8, and an apply would destroy them and change roles that both use.
A role change is made here, brought over to `project48` and applied from there.

This repository is **public**. Every commit on every branch is published and stays in history.

## Security gate

- Run the `public-repo-security` subagent (`.claude/agents/public-repo-security.md`):
  - before every `git push`, on the commits being pushed and the working tree;
  - before a commit that touches `.github/workflows/`, `bootstrap/`, `infra/`, `infra-agent/`,
    `gateway/policies/`, recordings, `results/`, `.gitignore` or this file;
  - after a change to the GitHub repository settings (ruleset, Actions permissions).
- Verdict BLOCK: do not commit or push. Tell the owner every BLOCK finding and propose the fix.
- Verdict WARN: tell the owner the findings and push only after the owner agrees.
- Verdict PASS: go ahead, and say in one line that the check passed.
- If the agent reports that a secret is already on GitHub, the first step is to revoke or rotate it.
  Rewriting history comes after and is the owner's decision.

## Never commit

- AWS access keys, any token or password, private keys.
- Terraform state, plan files, any `*.tfvars` other than `*.tfvars.example` and `infra-agent/agent.auto.tfvars`
  (only `live_version` and `platform_version`, PLAN.md T1), any `backend.hcl`.
- An AWS account ID. Templates take it from Terraform (`${account_id}`); tests use `111122223333`.
- A recording, evidence text or prompt dump that has not gone through redaction.
- The map from case ID to drill goes to Git but **never** to the evidence bucket.
- The owner's personal email address or absolute paths with the Windows user name. Commits use the
  GitHub noreply address set in the local git config.

## IAM rules (the point of this brief)

- Every IAM role is defined in `bootstrap/`, one inline policy per role in
  `bootstrap/policies/<role>.json.tftpl`, and a golden file in `bootstrap/tests/golden/<role>.json`.
  A change to a policy changes its golden file in the same pull request.
- The one managed policy is `rl-agent-stack` (`bootstrap/policies/parts/agent-stack.json.tftpl`),
  attached to `rl-apply` and `rl-ci-agent-deploy` only, because the inline limit of `rl-apply` is
  used up (`bootstrap/policies/README.md`). No other managed policy.
- No wildcard in an action, ever. `"Resource": "*"` only for the actions listed in
  `bootstrap/tests/roles.tftest.hcl`, each with a region condition.
- When an apply fails on a missing permission: add exactly the denied action on the narrowest resource,
  in a new permissions pull request. Never widen a role to make an apply pass.
- `rl-apply` has no IAM write except `iam:PassRole` on `role/rl/*` to Lambda and AgentCore.

## Agent and tool rules

- The tools are read-only. The model never chooses `source`: the code sets it.
- Every tool result is cut, redacted and hashed inside the function, before it is returned.
- An expected error is returned as `{"error", "retryable"}`; a tool function never raises for it.
- A violation (schema, evidence ID, unknown tool, step or token budget, policy) ends as `escalate`.
  Never "repair" a model answer into a valid one. The one exception is the brief's: a malformed
  tool call from Nova Lite gets one repair turn, then escalates, and the event is counted.
- The agent gets no write tool, and it only reads and proposes.
- Nothing reaches telemetry (spans, logs, metrics) that is not on the allow-list in
  `agent/telemetry.py`: no evidence text, no prompt, no model answer.
- The agent zip is built only on Linux (WSL or the `ubuntu-24.04-arm` runner), never in PowerShell.

## AWS

- Claude's AWS identity is the IAM user `claude-ro` (profile `default`, `ReadOnlyAccess`). Claude
  uses it for checks and for `terraform plan -lock=false` of `bootstrap/`, and `rl-plan` (once it
  exists) for `infra/`. The owner's identity for every write is `tf-admin`.
- Owner-only, never Claude: `terraform apply`, `tools/apply.py`, `tools/probe_ai.py`, the profiles
  `tf-admin`, `rl-apply` and `rl-operator`, the tools for the live agent (`tools/triage.py`,
  `agent_switch.py`, `drill.py`, `killswitch_test.py`, `rollback_test.py`, `stop_sessions.py` and
  `kill_switch.py`), changes to `~/.aws/config`, the AWS console. On GitHub: approving a deployment
  in the environment `prod`, secrets, variables, environments, rulesets and repository settings.
  `.claude/settings.json` denies these commands.
- Claude never reads `~/.aws/credentials`, never prints a key or an `AWS_*` credential variable and
  never runs `aws configure`; `.claude/settings.json` denies these too. To see which identity a
  profile is, Claude calls `sts get-caller-identity`.
- Commands for the owner are written for the shell they will run in. The Terminal panel of the
  Claude app opens WSL bash: call Windows tools with `.exe` (`aws.exe`, `terraform.exe`, the venv
  `python.exe`), and give a profile to a Windows tool for one command only:
  `WSLENV=AWS_PROFILE AWS_PROFILE=<profile> terraform.exe ...`. Never `export` an admin profile.
- Claude may make single test calls as `rl-triage` (smoke test, one case). A full live run or the live
  decision matrix is started only when the owner asks.
- CI has **no** AWS access today: no `id-token: write`, no AWS secrets or variables
  (`docs/adr/0001-no-aws-access-from-ci.md`). From Session B, ADR 0007 allows exactly one exception:
  the `plan`, `apply` and `publish` jobs of `terraform.yml` and `release.yml` assume
  `rl-ci-agent-plan` or `rl-ci-agent-deploy` through GitHub OIDC, for `infra-agent/` and the agent
  zip only. No AWS secret, ever. The OIDC provider belongs to `projekt41` and is only read here.

## Conventions

- `main` is protected by the ruleset `main-protection`. Work on a branch and merge through a pull
  request; direct pushes to `main` are rejected.
- Merge pull requests with the rebase method only (`gh pr merge --rebase`). After every merge, check the
  new commits' author emails.
- Repository files are written in English.
- Region `eu-north-1` only (the account's SCP allows no other).
- Tags: `Project = aws-reliability-lab`, `Repo = project47`, `ManagedBy = <root module>`. AgentCore gateway targets and policies take no
  tags: that is the one exception.
- Python 3.12 for the Lambda functions and the tools; Python 3.13 for the agent, its tests and the
  Runtime (PLAN.md, A1). On Windows, call AWS from Python with boto3, not with JSON arguments to `aws`.
- Terraform version pinned in `.terraform-version`; every `.terraform.lock.hcl` is committed with hashes
  for `windows_amd64` and `linux_amd64`.
- Owner-only steps in PLAN.md are not done by Claude unless the owner asks.

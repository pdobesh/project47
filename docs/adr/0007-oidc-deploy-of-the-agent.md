# ADR 0007: GitHub OIDC for the deploy of the agent

Date: 2026-12-16. Status: accepted by the owner on 2026-12-17 (in the chat of the session that
prepares Session B; the pull request that records it adds no job yet). The first job that assumes a
role comes in a later pull request (PLAN.md, Session B, step B1).

Supersedes ADR 0001 for one thing only: the deploy of `infra-agent/` and the upload of the agent zip.
Everything else in ADR 0001 stays: tests, replays, `terraform test` and the packaging of the zip run
without any AWS identity.

## Context

Brief 7 deploys the triage agent to AgentCore Runtime. On 2026-12-14 the owner chose to run the zip
upload and `terraform apply` in GitHub Actions. At that time the account could not have an IAM OIDC
provider (ADR 0001), so the only way was long-lived access keys in GitHub secrets.

That premise changed on 2026-12-14 at 16:56 UTC. The Free plan SCP no longer denies
`iam:CreateOpenIDConnectProvider`, and `projekt41` (Brief 1) created the provider
`token.actions.githubusercontent.com` with the audience `sts.amazonaws.com`. `project45b` (Brief 5b)
runs Terraform in GitHub Actions with it. Its negative tests O-1 to O-3 showed that a token from a
wrong workflow, branch or environment is refused.

This repository is public. Any signed-in GitHub user can read its run logs and download its
artifacts.

## Decision

1. GitHub stores no AWS credential. The one repository secret is `ACCOUNT_ID`, an identifier.
2. Two IAM roles under `/rl/ci/`, defined in `bootstrap/` with templates and golden files:
   - `rl-ci-agent-plan`: reads what `infra-agent/` refreshes, takes the state lock, writes saved plans
     under `project47/plans/`.
   - `rl-ci-agent-deploy`: changes the runtime, its endpoints, its log group, metric filters and alarm,
     uploads the zip, writes the `infra-agent` state.
   Neither role can change IAM (except `iam:PassRole` on `rl-agent` to AgentCore and the one
   service-linked role), the OIDC provider, the gateways, the policy engine or the other state files.
3. Trust: `sts:AssumeRoleWithWebIdentity`, `StringEquals` only, `aud = sts.amazonaws.com`, `sub` with
   the numeric owner and repository IDs. The plan role trusts pull requests of `terraform.yml` and
   `main` runs of `terraform.yml` and `release.yml`, pinned by `job_workflow_ref`. The deploy role
   trusts only the environment `prod` (required reviewer: the owner, admins cannot bypass,
   branch `main` only), pinned by `job_workflow_ref` and `ref = refs/heads/main`.
4. Credentials come from `tools/oidc_env.sh` of Brief 5b: the token goes to a mode-600 file and is
   masked; `aws-actions/configure-aws-credentials` is not used. `id-token: write` is set only on the
   jobs that assume a role.
5. Saved plans go to S3, never to a GitHub artifact. The apply job checks the plan file's SHA-256
   against the plan job's output before it applies, and deletes the file afterwards.
6. `bootstrap/` and `infra/` stay local applies by the owner with `tools/apply.py`. CI never plans or
   applies them.

## Consequences

- A leaked GitHub token or a compromised action can at most get a one-hour session of one role, and
  only from the reviewed workflow files on `main` (deploy role: also only after the owner's approval).
- The pipeline depends on the OIDC provider of `projekt41`. If it is removed, every plan fails loudly
  on the data source; the break-glass path is `tools/apply.py infra-agent` as `rl-apply`.
- The security agent keeps blocking any secret named `AWS*`. It gets the OIDC rules of Brief 5b's
  agent in the same pull request as the first job that assumes a role.
- Long-lived keys of an earlier private project still exist in the account (Brief 5b, section 1b).
  This ADR does not change them; restricting or retiring them is the owner's decision.

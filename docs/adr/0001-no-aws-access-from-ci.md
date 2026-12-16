# ADR 0001: No AWS access from CI

Date: 2026-12-13. Status: accepted.

In project47: superseded for the deploy of `infra-agent/` and the agent zip only, by
`0007-oidc-deploy-of-the-agent.md` (proposed). The premise "no OIDC provider" no longer holds since
2026-12-14.

## Context

Brief 5 says GitHub Actions cannot reach AWS in this account and points to
`docs/adr/0002-no-oidc-in-this-account.md` of an earlier brief. That file does not exist (Briefs 3 and 4
were not done), so the fact is recorded here.

The account is on the AWS Free plan. Its organization's service control policy denies
`iam:CreateOpenIDConnectProvider` to every principal, the owner's admin identity included. The owner hit
this on 2026-11-12 in an earlier exercise, and on 2026-12-13 the account still has no IAM OIDC identity
provider. GitHub OIDC is therefore impossible, whatever the role trust policies say.

That earlier exercise worked around it with IAM users whose long-lived access keys sit in GitHub Secrets
of a private repository. This repository is public, the brief wants CI free and repeatable, and the
agent's evaluation does not need AWS once the model responses are recorded.

The agent's evaluation must still run on every pull request that touches `triage-agent/`.

## Decision

CI has no AWS identity of any kind: no OIDC (not possible here), no `id-token: write`, no AWS access keys
in secrets, no AWS repository variables. Every call to Bedrock happens on the owner's machine with
profile `rl-triage`. Each live run saves every raw model response under `triage-agent/recordings/<date>/`,
after redaction. CI runs `python -m evals.run --replay <dir>`, which feeds those recordings through the
same parsing, schema check, evidence-reference check, policy and metrics, and fails on regressions.

Replay rebuilds every request and compares its SHA-256 with the recorded one. A mismatch means the prompt
or the tools changed and the recordings are stale; replay then fails with "re-record".

## Consequences

- CI is free and repeatable: the same recordings give the same metrics on every run.
- A pull request cannot spend money or use the AWS account, whoever opens it, and no AWS key can leak from
  a public repository's CI.
- Replay does **not** test the IAM role, throttling and backoff, latency, or how the current model
  version behaves. A model update changes nothing in CI until someone re-records.
- Changing the system prompt or a tool needs a new local live run and new recordings in the same pull request.

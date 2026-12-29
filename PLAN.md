# Plan: Brief 7 — Live triage agent on AgentCore Runtime

The triage agent of Brief 5 goes live. It runs on Amazon Bedrock AgentCore Runtime under its own
role (`rl-agent`), reads real evidence through the gateway of Brief 6 and returns a version 2
proposal. It has hard limits, a kill switch, traces and a named endpoint (`live`) that is pinned to
one version and can be rolled back. It still only reads and proposes.

Status: Session A started on 2026-12-16 (owner's go-ahead). Phase 0: the tree is a copy of
`project46` at `6a35da8` (commit `ba1c969`), branch `phase-0-skeleton`. Working folder:
`C:\pokusy\project47`. Repository: not created yet. Planned: `pdobesh/project47`, **public**, same rules as `project45`.
Owner decision 2026-12-14: the zip upload and `terraform apply` run in GitHub Actions. Since
2026-12-16 this plan does that with GitHub OIDC and no stored AWS credential (D1): the account has
had an OIDC provider since 2026-12-14, and Brief 5b runs Terraform in Actions with it. Names, roles,
templates, `rl_common` and state come from Brief 6 (`project46`), and from Briefs 3 and 5b where
they own an interface (section 2).

Plan written 2026-12-14 from version 2 of the brief. Facts marked *(checked 2026-12-14)* were read
that day with the read-only profile, from the locally installed Terraform provider, or from the
AWS Price List API. Tooling: GitHub (public repository), GitHub Actions, Terraform, one AWS account
on the Free plan.

---

## Status on 2026-12-22 and the steps to the end

Checked read-only on 2026-12-22 at 17:50 UTC: `git`, `gh`, AWS as `claude-ro`. The rows on `main`, the
Runtime, the logs, `terraform.yml` and the node were checked again on 2026-12-23 after 14:00 UTC, the zip
that morning. This section is the working list; the progress notes further down keep the history.

### Verified state

| Item | State | Evidence |
|---|---|---|
| `main` | `ea94ec7` (pull request 43, 2026-12-23). Session A is done except A6's move of `agent/local.py` onto the Strands core and `responses/turn<k>.json` (A7). Steps 1 to 10b are done. | `git log origin/main`, `gh pr list` |
| Runtime | `rl_agent-JwXDrG2BM9` `READY` with three versions. Version 2 is release `2026.12.22-3` (commit `01e1f9b`) and accepts the gateway's tool list. Version 3 is release `2026.12.23-6` (commit `f129237`) with the telemetry filter and the corrected answer tool; it is `READY` since 2026-12-23 08:15 UTC, and `live` serves it since 14:02 UTC. The model has run on it twice (next section). | `get-agent-runtime`, `list-agent-runtime-endpoints` |
| Logs and alarm | The log groups of `live` (three metric filters) and `DEFAULT` keep 14 days. The alarm `rl_agent-tokens-5m` is `OK`. The filter for `escalated` is corrected, and all three metrics have data. | `describe-log-groups`, `describe-metric-filters`, `describe-alarms` |
| Roles | 18 `rl-*` roles. `rl-operator` is new (2026-12-21 15:24 UTC) and equals its golden file. `rl-agent-stack` is at `v5` with two attachments (`rl-apply` and `rl-ci-agent-deploy`, read by name on 2026-12-18). | `iam list-roles`, `get-role-policy`, `get-policy` |
| Parameters | `/rl/agent/enabled` = `true`, `/rl/agent/gateway-url`, `/rl/agent/cases-gateway-url`. | `ssm describe-parameters` |
| Gateways | `rl-tools-cases` and `rl-tools-live` `READY`, both policy engines in `ENFORCE`. Since 2026-12-18 15:29 UTC both also have the target `proposal` of Brief 8. | `get-gateway`, `list-gateway-targets` |
| Zip | `agent/agent.zip`, four versions. The newest one (2026-12-23 07:30 UTC) is deployed as version 3. | `s3api list-object-versions` |
| `terraform.yml` on `main` | green; its last apply moved `live` to version 3. | run 51325912903 |
| Node for live runs | Started and stopped by the owner; a start creates a new node (the last one: `project43`, 2026-12-23 08:06 UTC). No node runs now. Each node carries the `Project` tag of its own repository. Until step 13 is applied, the live tool on AWS sends to `Project = aws-reliability-lab` and answers `no_target` (risk 36, and row 19 of the selfcheck). | `ec2 describe-instances` |
| Not written yet | `runbooks/agent-degraded.md` (it needs the times of steps 11 and 12); `reference-agentcore.md` is not in the repository. | file tree |

### The first model runs on the Runtime

On 2026-12-23 at 14:05 and 14:11 UTC the owner called the agent on version 3 with
`NodeFilesystemAlmostFull`. Both runs went the same way: three turns, 6 134 tokens, two calls of
`get_evidence` that ended as `no_target`, and the model's own proposal `escalate`. No limit or check stopped
them. Each session was stopped after 20 to 23 seconds.

A search of the Runtime log groups, `aws/spans` and the gateway and function logs found nothing of the
system prompt, the runbooks or the answer. The spans carry the session, the release and the prompt hash; the
run line and the three metrics are there (`tokens_total` 6 134, `tool_errors` 2, `escalated` 1 per run). AWS
adds 14 attributes of its own to the agent's spans after the filter; they hold only metadata such as the model
name and token counts. **Evidence text could not be tested, because no run had any.** That is the canary run
of step 15, and the first runs of step 14 are searched too.

Why the model did not run earlier: the triage run of 2026-12-22 16:58:28 UTC reached version 1, four seconds
before `live` switched. It ended as `escalate` with the reason `gateway_error` before the first model call: version 1
requires that the live gateway serves exactly the agent's own two tools, and since 2026-12-18 the gateway
also shows the tool `proposal___submit_proposal` of Brief 8. Version 2 has the corrected check.

Version 2 must not run the model. O2 and O3 were decided but never written as code; this list named only
their check, in step 15. With the defaults of the AWS distribution a model run writes the system prompt, the
evidence and the answer to CloudWatch. A local start through the real distribution showed it on 2026-12-22:
without the filter all seven kinds of canary strings get out, with it none. The owner decided the same day:
the filter first. It is in version 3.

### What the first runs with the real model showed

No record shows the Strands core with a real model before 2026-12-22. That day it made seven local runs
with Nova Lite (`rl-triage`, cases gateway, about 66 000 tokens, less than one cent), all with the filter on.
No line of the prompt, the evidence or the answer was in the output. `disk-01` ended right in 4 of 4 runs,
`release-01` in 1 of 3.

- **The answer tool said less than the check demands.** Strands builds `report_triage` from the Pydantic
  model. It took the nullable field `revert_commit` off the list of required fields, and the patterns of
  schema 2 were missing. The model then left the field out, or gave the short commit hash, which ends the
  run as `escalate` with the reason `schema`.
- **A series of 32 runs compared that description with schema 2's own** (2026-12-22, started by the
  owner; `rl-triage`, two recorded cases, both descriptions in turn, 297 000 tokens, about two cents). The
  rule was fixed before the first run: take the correction only if fewer first answers are refused and not
  fewer runs end right. It was met, so the tool now describes its fields as schema 2 does.

  | | description until now | as schema 2 |
  |---|---|---|
  | first answer refused | 10 of 16 | 6 of 16 |
  | … on `disk-01` | 8 of 8 | 6 of 8 |
  | … on `release-01` | 2 of 8 | 0 of 8 |
  | ended right (root cause and action class) | 4 of 16 | 12 of 16 |
  | … on `disk-01` | 4 of 8 | 8 of 8 |
  | … on `release-01` | 0 of 8 | 4 of 8 |
  | tokens per run | 8 271 | 10 325 |

  Two cases, and runs of one case resemble each other: this compares two descriptions and is no success
  rate. The tokens go up because wrong runs with the old description often ended after two turns. In the
  right runs of `release-01` the commit is null, which schema 2 allows, although the full SHA is in the
  evidence.
- **What the correction does not solve.** On `disk-01` the first answer still left `revert_commit` out in
  6 of 8 runs, which costs a turn. On `release-01` the short commit hash still ended 4 of 8 runs: its pattern
  was checked only after Strands, so the model got no second attempt.
- **A short commit hash now gets the one repair turn of A5** (owner's decision, 2026-12-22). The answer tool
  checks the pattern itself, and a second wrong answer still escalates. The tool the model sees is the same to
  the byte, so the series stays valid and an answer that is right at once does not change. The repair is tested
  with a fake model only: in the one run with the real model the commit was null. It can matter in step 14,
  because `oom-kill` is answered with `propose_pr` too.
- **A refused answer was not counted.** `malformed_tool_calls` stayed 0, because the guard left the answer
  tool to Strands. A5 wants every such event counted, and now it is.

### Shared state with `project48` (Brief 8)

`project48` uses the same three state keys: `project47/bootstrap`, `project47/infra` and
`project47/infra-agent` (its `backend.hcl.example` files). Into `project47/bootstrap` it applied
`rl-approval-flow`, `rl-approval-fn`, `rl-proposal-fn` and `rl-approver` on 2026-12-18 (tag `Repo =
project47`). Its `bootstrap/` is this one plus Brief 8: four roles and changes to `rl-plan`, `rl-apply`,
`rl-gateway-live` and `rl-gateway-cases`. Its `infra/` and `infra-agent/` were older copies of this
repository's on 2026-12-18: its `infra/` had `cases_policy_mode = "LOG_ONLY"` and no cases URL parameter.

Proposal S1 (owner decides):
- `bootstrap/` is applied **only from `project48`**. A permissions change for Brief 7 is written and
  tested here with its golden files, merged here, ported to `project48` in its own pull request and
  applied there. `bootstrap/` of this repository is never applied: its plan destroys the 16 Brief 8
  resources.
- `infra/` and `infra-agent/` are applied **only from this repository** (`infra/` with `apply.py`,
  `infra-agent/` through the pipeline). `project48` applies neither: its `infra/` would set the cases
  gateway back to `LOG_ONLY` and delete the cases URL parameter.
- The teardown of the CI roles at the end of Brief 7 is a bootstrap pull request in `project48`.
- Not chosen: bringing the Brief 8 roles here (two repositories would keep diverging copies of roles
  that are still changing), and splitting the state by role (`rl-plan`, `rl-apply` and
  `rl-gateway-live` carry statements of both briefs, so no clean split exists).
- Guard (Claude, own pull requests): `tools/apply.py bootstrap` here refuses and names `project48`;
  `apply.py infra` and `infra-agent` in `project48` refuse and name this repository.

All five permission changes since 2026-12-18 went the way of the first rule (`project48` pull requests
15, 18, 20, 22 and 25). The order that works is: merge the port, apply `bootstrap/`, then merge here. A
merge here that touches `bootstrap/**` starts `terraform.yml`, whose apply needs the new permission.

### Steps to the end, in order

**O** = owner only (CLAUDE.md), **C** = Claude.

Progress on 2026-12-18:
- Steps 1 and 2: the port is `project48` pull request 15 (`87c8ade`), and the owner applied `bootstrap/`
  from `project48` `main`. `rl-plan`, `rl-ci-agent-plan` and `rl-agent-stack` carry `s3:GetObjectTagging`
  and the cases URL parameter. `project48` has no `.venv`, and its `apply.py` runs with `py.exe -3.12`.
- Step 3: the owner applied `infra/` from `C:\pokusy\project47-apply`, the checkout of `main`, using the
  venv of `C:\pokusy\project47`, because the Lambda build needs PyYAML. `/rl/agent/cases-gateway-url`
  exists and both gateways are still in `ENFORCE`.
- Step 4: the owner approved `publish` of run 50310283467, which uploaded zip version 2 at 16:23 UTC. Its
  log shows the role `rl-ci-agent-deploy`, the claims `environment:prod` and
  `release.yml@refs/heads/main`, and the account masked; the account ID does not occur in the log.
- Step 5: release pull request 28 (`2026.12.18-2`, commit `a1ed777`) replaces pull request 22, which was
  closed. `release.json` passed the security gate before `release_pr.py` pushed it.
- Step 6: pull request 28 was merged as `23259dc` after Claude read its plan: 7 to add, 0 to change, 0 to
  destroy.
- Brief 6 B7, kill switch: done by the owner (`a6b1d8c`), so step 11 covers B5 only.

Progress on 2026-12-21:
- Step 7: done with the fourth apply (run 50804935616, 7 added). `CreateAgentRuntime` also checks
  `CreateAgentRuntimeEndpoint` on the create-time placeholder, and `TagResource` on the workload identity
  and on its directory. Each failed apply (runs 50341105863, 50783685597 and 50800436826) showed one of
  them, and each was added by one pull request here (30, 31, 32) and one port (`project48` 18, 20, 22).
  No failed apply left anything in AWS.
- AgentCore creates the log group of `DEFAULT` itself. Pull request 33 imports it into `infra-agent/` with
  14 days and the lab tags (run 50807219355). The `import` block in `infra-agent/main.tf` names this
  runtime: remove it before an apply that creates a new one.
- Step 8: the owner chose proposal S2, a new role `rl-operator` (pull request 34, `project48` 25), and
  D8 and K2 are changed to match. The owner applied it from the worktree `C:\pokusy\project48-port`,
  detached at `origin/main`, with `--skip-git-check`, because `main` in `C:\pokusy\project48` held
  unpushed work of Brief 8.

Progress on 2026-12-22:
- Step 9: `--info` on `live` returned the release and the prompt hash of `release.json`. On `DEFAULT` it
  ended in `AccessDeniedException` (T7), and the log group of `DEFAULT` has no event of that day.
- Step 10: 6 of 6 rows as expected. Row 19 was allowed and ended in `no_target`
  (`results/gateway/matrix-2026-12-22-rl-agent.json`).
- Step 10a: the owner approved `publish` of run 50334531169 and both applies. Pull request 36 released
  `2026.12.22-3` as version 2 and pull request 37 switched `live` to it. The triage run that belongs to this
  step waits for the telemetry filter (step 10b).
- Step 10b, first part: pull request 38 (telemetry filter) was merged as `ad8d37d`. Its `release.yml` run
  51136177370 is left waiting for the approval, because the correction of the answer tool below makes a
  newer release that replaces it.
- The operator tools sent a slow request again: by default botocore waits 60 s for an answer and makes up to
  three attempts, and each one is a model run. They now wait 180 s and send it once.
- All sessions are `stopped` in `results/agent/sessions.jsonl`.

Progress on 2026-12-23:
- Pull request 40 (short commit hash) was merged as `f129237`. The owner approved `publish` of its `release.yml`
  run 51271724945: release `2026.12.23-6`, which becomes version 3. The runs 51136177370 and 51156585154 of
  pull requests 38 and 39 stay unapproved, because this release contains their changes.
- The owner denied Claude the five other tools for the live agent in `.claude/settings.json`, and `CLAUDE.md`
  names them owner-only.
- The mask of the run records does not know EC2 instance IDs and node names such as `ip-10-0-1-23`. An answer
  that quotes one would go to Git. The rule comes with step 12, before the runs of step 14.
- `project43-node` ran 13.5 hours instead of about 9.5. The stop started in the evening waited for its approval
  in the environment `infra`, and the nightly reaper waited behind it: both use the concurrency group
  `terraform-project43`. `project44` is built the same way. So after a live run the stop has to be approved
  too, and the node is off when `tools/session.py status` says `node: off`.
- Pull requests 41 (tools for the live runs) and 42 (release `2026.12.23-6`) were merged as `6df9957`. The owner
  approved the apply of run 51278614709, which created version 3. `live` moves to it with the next pull request.
- The owner decided S3: the tag `RlLiveTarget = true` for the nodes the agent may read (step 13). The new text of
  the backup runbook comes with it. Its effect on the recorded backup cases is not measured.
- Both gateways write the whole request and answer of a tool call to their application log. B5 recorded that on
  2026-12-17 (`docs/observations.md`) and left it so, because the text is redacted first; nobody compared it with O2,
  which allows no evidence text there. The owner decided that the live gateway leaves the message bodies out. It is
  part of step 13, before the first evidence of a real node: the log delivery in `infra/`, and the action
  `logs:UpdateDeliveryConfiguration` for `rl-apply` in `bootstrap/`. The cases gateway keeps them.
- Pull request 43 (`live_version = "3"` and the metric filter `{ $.escalated IS TRUE }`) was merged as `ea94ec7`.
  The owner approved the apply of run 51325912903; `live` serves version 3 since 14:02 UTC. The first two model
  runs followed, and the search of the logs found no leak: step 10b is done.
- Step 13 is applied (2026-12-24). Its check, a live call that returns evidence, is open: it needs a running node, so
  the first run of step 14 closes it. `bootstrap/` was applied from `project48`, `infra/` from here (pull request 44), and
  the node tag from `project43` (pull request 36) and `project44` (pull request 19). The gateway selfcheck as
  `rl-agent` passed 6 of 6 with no node running. In the logs of that hour the live gateway had no message body.
  No evidence text, runbook or canary string was in the live gateway, Runtime or function logs, or in the spans;
  the log of the cases gateway has the canary once, as expected. So the first half of the canary check is done; the
  second half is the first `disk-full` run of step 14, because no run has had evidence yet.
- Step 11 is done (2026-12-24, `results/killswitch/20261224T174801Z.json`): the first run that was refused ended
  13 s after `off` was confirmed, and the run after `on` answered normally. The resolution is one run length plus
  the cache of up to 10 s (K1).

- Step 12 is done (2026-12-26, `results/rollback/20261226T113641Z.json`). Version 4 (release `2026.12.25-8`, prompt
  hash `f0879b7c`) has the new mask and records the model's responses. The rollback from 4 to 3 took 12 s after the
  apply started, and 701 s after the merge, most of it waiting for the approval. `live` goes back to 4 for step 14.

Progress on 2026-12-28 (steps 13, 14 and 16; the runs are of 2026-12-26 to 2026-12-28):
- Step 13 is checked: the first `disk-full` run of step 14 (`20261226T211131Z`) got evidence from a live node.
- Step 14 is done with six counting runs on release `2026.12.26-9`, two per drill. The root cause is the
  expected one in three of them: `disk-full` once and `oom-kill` twice.
- One `disk-full` run (`20261227T165211Z`) ended as `escalate` with the reason `structured_output`, after two
  malformed tool calls.
- Both `silent-stop` runs (`20261227T203554Z` and `20261228T113847Z`) are wrong: the model called it a false
  alarm (`no_action`) without reading the runbook, and cited a limit of 48 hours for a daily backup. During the
  first of them the `disk-full` drill of another session was active on the node.
- Run `20261228T104038Z-silent-stop` does not count: another session had turned the agent switch off, so the
  run was refused (`agent_disabled`) before any evidence. The record stays as written. `tools/cost_report.py`
  leaves such a run out of the table and the six, names it under the table and counts its cost.
- The runs returned no trace ID. `tools/fill_trace_ids.py` took it from `aws/spans` and marks it in each
  `drill.json`.
- The log search (`tools/log_check.py`, on `main` since pull request 51) passed for all six counting
  runs: no prompt, runbook, answer or evidence text in the logs and spans. In the log of the function `rl-tool-live` the search found no
  ID of the run (the control), so for that one log it does not show that it could have found the run.
- Step 16, the records part: `cost_report.py --validate` passes and `--readme` has written both sections. All
  sessions in the ledger are stopped, and no node ran after the stop of `project44` on 2026-12-28. On 2026-12-28 the owner ran `tools/stop_sessions.py`: it found no open session. Step 16 is done.

Closed on 2026-12-28 by the owner's decision (the short way):
- Step 15, done in part: `agent.local` runs on the core and a test compares it with the Runtime (acceptance
  check 1), the model responses are recorded, the logs were searched after the live runs and the runbook
  `runbooks/agent-degraded.md` is written. Left out: a further canary run, the alarm check (O3) and six more runs.
- Step 17 is deferred, not done: the runtime, its endpoint, log groups, filters and alarm stay, CI keeps
  `rl-ci-agent-plan` and `rl-ci-agent-deploy`, and `rl-operator` stays. Before a teardown: `tools/apply.py`
  has no safe destroy of `infra-agent/` yet (it has to check the state key in `backend.hcl` and the profile),
  the AWS jobs leave the workflows first, and waiting `release` runs are rejected.

After the close, 2026-12-29: the nodes of `project43` and `project44` ran at the same time, both with
`RlLiveTarget = true`, and one `get_evidence` answer held the data of both clusters. The tag stays on
both (S3 above): each drill needs its own node, one at a time. `rl-tool-live` now enforces that. When
the command is listed on more than one instance, it answers `no_target` and reads and stores nothing.
The code is an existing one, so the released agent needs no change. In AWS only after the owner applies
`infra/`.

Steps 1 to 14 and 16 are done. The state of the others is in their rows:

| # | Step | Who | Needs | Done when |
|---|---|---|---|---|
| 11 | **Done 2026-12-24.** B5 kill switch: `tools/killswitch_test.py --alert NodeFilesystemAlmostFull` → `results/killswitch/`. The live tool reads the switch before it looks for a node, so the test does not wait for step 13 | O | 10b | record committed by C |
| 12 | **Done 2026-12-26.** B2 rollback: C changes one word of the prompt and adds the missing mask to `agent/mcp_client.py` (pull request) → O approves `publish` → release pull request (version 4) → O approves the apply → pull request `live_version = "4"` → apply → `--info` shows the new hash → pull request `live_version = "3"` → merge, O runs `tools/rollback_test.py` and approves the apply. The way back is to version 3: version 1 cannot triage and version 2 has no telemetry filter. The change must be in the prompt, because `rollback_test.py` tells the versions apart by the prompt hash, and versions 1 to 3 share one. The mask works on the computer that writes the record, so the way back to version 3 does not take it away | C pull requests, O approvals and the test | 10b | `results/rollback/<UTC>.json` |
| 13 | **Done: applied 2026-12-24, checked with the run of 2026-12-26.** Node for live runs (proposal S3, decided by the owner on 2026-12-23): the live tool and the `SendCommand` condition of `rl-tool-live` use the tag `RlLiveTarget = true`. They leave `Project = aws-reliability-lab`, because Brief 8 sends a document that changes things to nodes with that tag. The nodes of `project43` and `project44` get the new tag. The document `rl-evidence` now fits these nodes: their k3s node name, the backup timer of `project44`, and an answer of at most 4,000 characters. The application log of the live gateway leaves out the message bodies, so no evidence text (O2). Order: the port of `bootstrap/` is merged in `project48` and applied there, then the pull request here is merged and `infra/` applied, then one line in `infra/main.tf` of `project43` and of `project44`, merged while no node runs: the merge starts an apply that stops a running node, and until the owner approves it, it holds back a stop and the nightly reaper | C pull requests, O approvals and applies | — | a live call returns evidence, not `no_target` |
| 14 | **Done 2026-12-28.** B4: two runs each of `disk-full`, `oom-kill` (`project43` node) and `silent-stop` (`project44` node, about 17 minutes each) with `tools/drill.py --with-agent <scenario> --repo <folder>`. It runs the drill of the other repository, calls the agent when the alert fires and lets the drill recover after the answer. The alerts have other names there (`DrillFilesystemAlmostFull`, `AppPodRestarting`, `BackupTooOld`), so the tool passes the name that has a runbook here. `project44` backs up every 5 minutes, and by the old text of `gateway/runbooks/database-backup-stale.md` a backup of 17 minutes ago was no problem. Step 13 deploys a text for any schedule | O runs, C records | 11, 12, 13 | six folders under `results/agent/`, each with a `drill.json`; after each session the node is off, with its stop approved |
| 15 | **Done in part 2026-12-28, the rest left out by the owner.** B6 SHOULD: canary run and searches (O2; the code is step 10b), alarm check (O3), runbook, six more runs (ADR 0006 is written); A6 rest (`agent/local.py` on the core) and `responses/turn<k>.json` | C writes, O runs | 14 | checks in section 9 |
| 16 | **Done 2026-12-28.** B7: `tools/stop_sessions.py`; nodes off; `tools/cost_report.py --validate`, then `--readme` (C runs it: it reads files only); README table "Agent, live", rollback and kill switch times | O runs, C writes | 15 | checkpoint B |
| 17 | **Deferred by the owner on 2026-12-28.** End: `apply.py infra-agent --allow-destroy`; remove both CI roles and `rl-operator` by a bootstrap pull request in `project48` | O | 16 | no runtime; roles gone |

Small open items: archive `project46`; a lifecycle rule for `project47/plans/`; apply the narrowed `main` trust of
`rl-ci-agent-plan` (`terraform.yml` only; changed here, not yet applied from `project48`); check the credit and the Bedrock budget e-mail.

---

## 0. Where things stand *(checked 2026-12-14, updated 2026-12-16)*

| Fact | Consequence for this plan |
|---|---|
| Earlier briefs *(read 2026-12-16 from the folders, Git and `gh`)*:<br>- Brief 1 `projekt41`: done, acceptance passed 2026-12-16.<br>- Brief 2 `project42`: done (acceptance 2026-12-15); its node is gone.<br>- Brief 3 `project43`: Phases 1–2 merged (node `m7i-flex.large` on demand with `tools/session.py`, nightly reaper, kube-prometheus-stack). Phases 3–7 open: alert rules, runbooks, SSM documents `rl-drill` / `rl-evidence` / `rl-sync`, role `rl-operator`, `tools/drill.py`.<br>- Brief 4 `project44`: plan only, no repository.<br>- Brief 5 `project45`: Phases 1–5 done; the owner's sign-off of every `expected.json` is open.<br>- Brief 5b `project45b`: Phases 0–4 done, Phase 5 almost (test O-4 and screenshots left), Phases 6–8 open.<br>- Brief 6 `project46`: A0–A6 done (pull requests 1–15), next A7 (`agent/local.py`). Session B (live gateway, kill switch, policy engine, `rl-agent`, Transaction Search) not started.<br>`reference-agentcore.md` is in no repository. | Session A can start in part now (section 2, "Order"). Session B needs the end of Brief 6; its live runs also need Briefs 3 and 4. |
| AWS *(checked 2026-12-16 as `claude-ro`)*: roles `rl-plan`, `rl-apply`, `rl-triage` (path `/`), `rl-tool-cases`, `rl-gateway-cases` (`/rl/`), `rl-ci-plan`, `rl-ci-apply` (`/rl/ci/`, Brief 5b, trusted only by `project45b`). Gateway `rl-tools-cases-<suffix>` `READY`. Buckets `rl-artifacts-<account>-eu-north-1` and `rl-evidence-<account>-eu-north-1`. No `rl-agent`, no `rl-operator`, no live gateway, no `/rl/agent/*` parameter, no own SSM document, no runtime, no EC2 instance. Trace destination still `XRay`. | Session A needs nothing more in AWS. The names `rl-ci-plan` and `rl-ci-apply` are taken, so this repository's CI roles get other names (D1). `rl-operator` belongs to Brief 3 (D8). |
| The AgentCore control plane answers in `eu-north-1`; `list-agent-runtimes` is empty. Brief 6 created its gateway with `rl-apply` in 2 s, but only after two permissions it had not planned: `TagResource` on the create-time placeholder `gateway/${*}` (pull request 12) and `CreateWorkloadIdentity` on the default directory (pull request 13). | A runtime gets a workload identity and tags too, so A0 adds the same two statements for the runtime up front. Whether the Free plan allows `CreateAgentRuntime` is proven only by the first apply, so Session B starts with the smallest apply and stops on the exact error if it is denied. |
| The service-linked role `AWSServiceRoleForBedrockAgentCoreRuntimeIdentity` already exists. | The first runtime will not need `iam:CreateServiceLinkedRole` here. The permission is still added (step 0 of the brief), scoped to that one service name, so the code works in a clean account. |
| IAM OIDC provider `token.actions.githubusercontent.com` exists since 2026-12-14 16:56 UTC, owned by `projekt41/bootstrap`. The Free plan SCP had denied it on 2026-11-11; it no longer does (Brief 5b, section 1c). Brief 5b proved the trust pattern with real tokens (numeric IDs in `sub`, `job_workflow_ref`, an environment) and its negative tests O-1 to O-3 were refused. Long-lived keys of an earlier private project still exist (Brief 5b, section 1b). | D1: OIDC roles for this repository, no keys. The provider is read with a data source and never managed here. |
| GitHub-hosted runner `ubuntu-24.04-arm` (arm64, 4 vCPU, 16 GB) is free and unlimited on public repositories. | The zip is built and import-tested on arm64 in GitHub Actions without any AWS identity. Packaging does not wait for Brief 5b (`rl-ci-agent`). |
| `projekt41` and Brief 5b fixed how a public repository keeps the account ID out of logs, job summaries and comments (`ACCOUNT_ID` secret, `tools/mask.py`). Brief 5b keeps saved plans in S3 with a hash check, never in GitHub artifacts. Brief 6 A6 added masks for gateway suffixes and request IDs. | D5 takes all three. |
| AWS provider 6.75.0 (the version in the `project45` lock file) has `aws_bedrockagentcore_agent_runtime` and `aws_bedrockagentcore_agent_runtime_endpoint`. Read from the provider schema: `agent_runtime_artifact { code_configuration { entry_point, runtime, code { s3 { bucket, prefix, version_id } } } }`, `platform_version` (optional, computed), `lifecycle_configuration` as an **attribute** of type list of object, `authorizer_configuration` as an optional block. The endpoint has `name`, `agent_runtime_id`, `agent_runtime_version`. | The module can be written, validated and tested with a mocked provider in Session A. Tried with `terraform validate`: the brief's form `lifecycle_configuration = { … }` fails with "list of object required"; the one-element list `= [{ … }]` passes (decision T3). A runtime name with hyphens is rejected; underscores pass. |
| CloudWatch Transaction Search is off (`xray get-trace-segment-destination` → `XRay`). Bedrock model invocation logging is not configured. No log group under `/aws/bedrock-agentcore`. No CloudWatch alarm. | Brief 6 switches Transaction Search on in `bootstrap/` (B1, decision O2 there). Model invocation logging stays off: it would write prompts, and so evidence text, into logs. The canary check verifies that it is still off. |
| Prices in `eu-north-1`, AWS Price List API, publication 2026-11-30. Runtime, consumption-based: 0.0895 USD per vCPU-hour and 0.00945 USD per GB-hour; a second pair `vCPU-v2` 0.1276 and `Memory-v2` 0.0169. Gateway: 0.000005 USD per API invocation, 0.000025 USD per search invocation. Nova Lite on demand (publication 2026-12-11, from `project45`): 0.000065 USD per 1K input tokens, 0.00026 USD per 1K output tokens. | Section 8. The AgentCore pricing page lists only the second pair, as the rates of platform version V2 on arm64. The first pair is taken to be V1; the page does not say so. The estimate uses the V2 rates. |
| Platform version is `V1` or `V2`. Stockholm has both for arm64, plus Gateway and Observability. Since December 2026 a new runtime gets V2 when the field is omitted; the provider documentation still says V1. V1 is ready in seconds. V2 restores every session from a snapshot taken when the health check first passes; creates and updates take minutes; whatever exists before the snapshot (random values, timestamps, credentials) is shared by all sessions. | `platform_version` is always set (T2). The code follows the V2 rules, so it runs on both (A10). Which one is used is the owner's choice from the reference and goes into ADR 0006. |
| Local tools: Terraform 1.17.0, AWS CLI 2.39.5, `gh` (scopes `repo`, `workflow`), Python 3.12 on Windows. WSL `Ubuntu-24.04` is x86_64 with Python 3.12.3, **without `uv`**. | Phase 0 installs `uv` in WSL; `uv` brings Python 3.13 for the tests. Building arm64 from x86_64 works because only wheels are installed (`--only-binary=:all:`), no compilation. |
| Free plan: about 200 USD credits left (2026-12-13), the plan ends 2027-05-09. | Brief 7 costs about 1 to 2 USD (section 8). |

---

## 1. Target picture

```
GitHub (public repo project47)                         AWS eu-north-1 (Free plan)
┌────────────────────────────────────────────┐         ┌───────────────────────────────────────────────┐
│ agent.yml      PR + main        no AWS     │         │ OIDC provider (projekt41), read as data       │
│   pytest 3.13; arm64 package, zip test     │         │   trust: repo ID, workflow file, env prod     │
│ terraform.yml  PR + main                   │ OIDC    │ role rl-ci-agent-plan    read, lock, plans/   │
│   check  (no AWS) fmt, validate, test      │ token─► │ role rl-ci-agent-deploy  agent stack only     │
│   plan   → rl-ci-agent-plan                │         │                                               │
│          masked PR comment; plan file → S3 │ OIDC    │ S3 artifact bucket (Brief 6, versioned)       │
│   apply  env prod, owner approves ─────────┼ token─► │   agent/agent.zip, version ID                 │
│          → rl-ci-agent-deploy, hash check  │         │ AgentCore Runtime rl_agent                    │
│ release.yml    push to main (agent code)   │         │   versions 1, 2, … (immutable)                │
│   package (arm64, no AWS)                  │         │   endpoint DEFAULT → newest (not used)        │
│   publish env prod, owner approves ────────┼───────► │   endpoint live    → var.live_version         │
│          → rl-ci-agent-deploy, zip upload  │         │   execution role rl-agent                     │
│          → artifact release-json           │         │     │ Converse, Nova Lite   │ MCP + SigV4     │
└────────────────────────────────────────────┘         │     ▼                       ▼                 │
                                                       │ Bedrock               Gateway (Brief 6)       │
Owner laptop                                           │                         └ tool targets        │
┌────────────────────────────────────────────┐ Invoke  │                            └ SSM → k3s node   │
│ tools/release_pr.py   release-json → PR    │ SigV4   │ SSM parameter: kill switch, read by the tools │
│ tools/triage.py --alert <name>             │ ──────► │ CloudWatch: runtime logs, spans,              │
│ tools/drill.py --with-agent                │ as      │   3 metric filters, 1 alarm                   │
│ tools/agent_switch.py on | off | status    │ rl-     └───────────────────────────────────────────────┘
│ results/agent/<run id>/                    │ operator
└────────────────────────────────────────────┘
```

Every change to AWS in `infra-agent/` and every zip upload goes through a pull request, a plan
or a SHA-256 the owner can read, and an approval in the GitHub environment `prod`. GitHub holds no
AWS credential: a job that needs AWS gets a one-hour role session through OIDC. The laptop keeps
only what an operator does: invoking the agent, the kill switch, the drills. `bootstrap/` (IAM,
including the CI roles) and Brief 6's `infra/` (gateways, policies, buckets) stay local applies by
the owner with `tools/apply.py`.

Hops of one triage, with the identity and the log of each. The owner fills the last column from
real runs; it is the answer to understanding check 1.

| # | Hop | Identity | Log |
|---|---|---|---|
| 1 | Alert fires on the node | Prometheus and Alertmanager in the cluster | Alertmanager; drill record `alert_at` |
| 2 | `tools/drill.py --with-agent` sees the alert and calls `tools/triage.py` | owner, profile `rl-operator` | drill record |
| 3 | `InvokeAgentRuntime`, qualifier `live`, own session ID | `rl-operator`, SigV4 | CloudTrail; Runtime log group |
| 4 | The microVM of the pinned version runs `runtime_app.py` | execution role `rl-agent` | Runtime log group; span `invoke_agent` |
| 5 | Model turn (Converse, Nova Lite, `eu-north-1`) | `rl-agent` | span with token usage; saved raw response |
| 6 | Tool call over MCP to the gateway | `rl-agent`, SigV4 | span `execute_tool`; gateway log |
| 7 | Gateway target reads evidence from the node, after it checked the kill switch | the target's own role (Brief 6) | target log; SSM command history |
| 8 | Proposal returns, output policy applied, record written | `rl-agent`, then `rl-operator` on the laptop | `results/agent/<run id>/` |

---

## 2. What Brief 7 takes from earlier briefs

Confirm each item against the Brief 6 repository before Phase A1. Where a name differs, adapt the
name in this plan, not the content.

| From | Interface Brief 7 relies on | Today *(2026-12-16)* |
|---|---|---|
| Briefs 1 and 2 | Terraform base, OIDC provider, k3s node, the app; a node that runs only during a session (`rl-autostop` in the brief) | done. Brief 3 runs its own node on demand (`tools/session.py`, start and stop) with a nightly reaper (`reaper.yml`), which stands in for `rl-autostop`. No instance runs now |
| Brief 3 | `tools/drill.py` (profile `rl-operator`) with the drills `disk-full` and `oom-kill`; alert rules with `runbook_url`; SSM documents `rl-drill`, `rl-evidence`, `rl-sync`; the role `rl-operator` (trust: the owner's IAM user only) | Phases 3–7 open. Its node is tagged `Project = project43`, while Brief 6's live tool targets `Project = aws-reliability-lab` (L1 there): one of the two changes before B4. Brief 6 creates a stand-in `rl-evidence` (X1) only if Brief 3 has none; the two must not both manage it |
| Brief 4 | the drill `silent-stop` (a backup job that stops silently) and an Alertmanager receiver | plan only, no repository |
| Brief 5 | Converse loop, case corpus, recordings, `pricing.json` | done; Brief 6 A2b moved the tree to schema 2. Open: the owner's sign-off of `expected.json` |
| Brief 5b | The OIDC pattern for Terraform in Actions: trust with numeric IDs and `job_workflow_ref`, `tools/oidc_env.sh`, `tools/mask.py`, plan files in S3 with a hash check, `tools/check_workflows.py`, the security agent's OIDC rules | Phases 0–4 done, Phase 5 almost. Its roles `/rl/ci/rl-ci-plan` and `rl-ci-apply` serve its own lab only; it leaves `rl-ci-agent` to Briefs 7 and 10 |
| Brief 6, `rl_common/` | `schema.py` (schema 2: `schema_version`, `alert`, `root_cause`, `confidence`, `evidence_ids`, `action_class`, `runbook_step`, `revert_commit`, `summary`; `additionalProperties: false`), `policy.py` (the policy table), `evidence.py` (cut to 4 000 characters, redact, SHA-256 evidence ID, `unknown_ids()`), `errors.py` (closed set of error codes with `retryable`), `redact.py`. Standard library only at module level. | **done** (A2a, A2b), tested on Python 3.12 |
| Brief 6, gateways | `rl-tools-cases` (recorded evidence) and `rl-tools-live` (SSM on the node), IAM inbound, MCP, tools `cases___get_evidence`, `cases___get_runbook`, `live___get_evidence`, `live___get_runbook`; tool schemas in `gateway/tools.schema.json`; the expected tool list per role in `gateway/tests/expected_tools.yaml`. The code, never the model, sets `source` (`case:c001` or `live`). `agent/mcp_client.py`: `aws_iam_streamablehttp_client` of `mcp-proxy-for-aws` 2.0.1 with SigV4, `mcp` 2.3.0 in `legacy` mode because the gateways serve only protocol `2025-11-25`, its own HTTP client with the profile's CA bundle (so no `SSL_CERT_FILE`), a check of the gateway URL before signing, and a hook that records every HTTP 401 or 403 | cases gateway `READY` (A5), MCP client and smoke test (A6); live gateway: B3 |
| Brief 6, kill switch | parameter `/rl/agent/enabled`, String `true` / `false`; the live Lambda reads it on every call with a cache of at most 10 s; any read error means disabled; answer `{"error": "agent disabled", "retryable": false}`; `tools/kill_switch.py` | B2 |
| Brief 6, roles | `rl-apply` (trust: owner's admin user; `iam:PassRole` on `role/rl/*` to `bedrock-agentcore`; `TagResource` on `gateway/${*}`; `CreateWorkloadIdentity` for `rl-tools-*`), `rl-plan` (trust: `claude-ro`), `rl-triage` (Nova Lite + cases gateway only), `rl-agent` (path `/rl/`, trust `bedrock-agentcore.amazonaws.com`; Nova Lite, both gateways, Runtime logs, X-Ray, metrics in `bedrock-agentcore`). Every role has one policy template `bootstrap/policies/<role>.json.tftpl`, a golden file, `update_golden.py`, `check_golden.py`. | `rl-apply`, `rl-plan`, `rl-triage` applied; `rl-agent`: B1 |
| Brief 6, other | `rl-artifacts-<account>-eu-north-1` (versioned) in `infra/`; Transaction Search in `bootstrap/`; spans read from `aws/spans`; decision matrix rows 17–22 for `rl-agent` ("live in Brief 7"); `tools/apply.py` (owner applies a clean `origin/main`, refuses destroy without a flag, typed confirmation) | bucket: done (A3); Transaction Search: B1; matrix: B4; `apply.py`: done |

Order. `project47` is created from the final Brief 6 tree, so Brief 6 is finished first. What can
start now: steps 1 to 5 and 8 of Session A need only `rl_common` and the MCP client, both merged in
`project46`. They can be written in `project47` on a copy of `project46` at a named commit. The
later Brief 6 commits are then brought over once, before step 6, in one reviewed pull request
(`git fetch` from `project46`, rebase of the range). Until the state move of D7, nothing in the
copied `bootstrap/` or `infra/` is applied from `project47`. Steps 6 and 7 need Brief 6 A7
(`agent/local.py`). Session B needs Brief 6 Session B (live gateway, kill switch, `rl-agent`,
Transaction Search). Its live runs (step 13) need Brief 3 (drills, `rl-evidence`, `rl-operator`)
and Brief 4 (`silent-stop`). Brief 7 does not change schema 2; a change goes through `rl_common`
in its own pull request.

Brought over on 2026-12-17 (branch `claude/brief6-b3-b5-14c7b3`, not pushed): Brief 6 B3, B4 and B5
(`project46` up to `a7281d1`), cherry-picked without its `PLAN.md` changes: the policy engine `rl_tools`
with four Cedar policies and the live gateway, the offline decision matrix, and the log and trace
deliveries of both gateways. The gitleaks allowance of `project46` was skipped, because `acf1257` has a
narrower one. One commit on top adds the parameter `/rl/agent/gateway-url` (D7) to `infra/`: Brief 6 did
not write it.

Brought over on 2026-12-17 (branch `b6-matrix-bring-over`), from `project46` `c39ac70`, without its `PLAN.md`:
the record of B5 part 2 (`docs/observations.md`: the application log holds the policy decisions, `principal.id` is
the role ARN without a session name, the invoke span shows `LOG_ONLY_ASYNC`), and Brief 6 B6 so far: the live
decision matrix `tools/policy_matrix.py` with its tests, adapted to this repository's MCP client (`connect(...,
kind)`), and three reports in `results/gateway/`: the policy log events of B5, the first live run in `LOG_ONLY`
(14 of 15 rows; row 8, no `source`, is refused by the gateway's schema check before the function) and the second
run with the corrected expectation (15 of 15). The cases gateway is still in `LOG_ONLY`: the switch to `ENFORCE`,
the owner's apply of `infra/` and the matrix run again follow in their own pull request. Brief 6 B7 and B8 are
not brought over yet.

Brief 6 after the handover (written here, not in `project46`):
- B6: the default of `cases_policy_mode` is `ENFORCE` since `5fc75bc` (pull request #19; the plan as `rl-plan`
  showed that one change). The owner applied `infra/` on 2026-12-18 from a clean `main` (plan: 0 to add, 1 to
  change, 0 to destroy; the cases gateway mode only); a read afterwards showed both gateways in `ENFORCE`.
  **Live matrix in `ENFORCE` (owner asked), 2026-12-18: 15 of 15 rows as expected** as `rl-triage`
  (`results/gateway/matrix-2026-12-18-enforce.json`): rows 7 to 10 and 23 are now stopped at the gateway
  (`-32002 Tool Execution Denied`), the allowed rows and rows 11 to 14 are as in `LOG_ONLY`. The saved policy
  denial with its two spans is `results/gateway/policy-denial-2026-12-18-enforce.json` (row 7); the IAM
  denial is rows 13 and 14 of the same report. **B6 is done.** Not run: the rows of `rl-agent` (17 to 22, live
  in Brief 7), `claude-ro` (15) and the apply role (16).
- B7, identity proof (decision P2, brief step 15), 2026-12-18: `tools/identity_check.py` reads the deployed
  policies of `rl-agent` and `rl-triage` as `default` (read-only) and asks Access Analyzer
  `CheckAccessNotGranted` about six groups: SSM, Lambda, the state bucket, IAM, Step Functions, EC2. A control
  check (the model call each role has) must come back FAIL; a role that is not one inline policy named after it
  with nothing attached fails. If Access Analyzer is refused, `SimulatePrincipalPolicy` with
  `aws:RequestedRegion` runs instead and the report names it. Live: **16 of 16 as expected** with
  `CheckAccessNotGranted` (`results/gateway/identity-2026-12-18.json`); a run with `--method simulate` gave the
  same 16 of 16 and was not saved.
- B7, kill switch: no lab identity can reach the live tools today (only `rl-agent` may call the live gateway,
  and it has no runtime until Brief 7), so the owner decided on 2026-12-18 to call the function directly.
  `tools/killswitch_probe.py` invokes `rl-tool-live` with the tool name in the client context where the
  gateway puts it; it reads `/rl/agent/enabled` first, calls nothing if the value is not the expected one,
  and waits out the function's 10-second cache. It does not show the gateway, IAM or Cedar: that is the
  Brief 7 test `tools/killswitch_test.py`, through the runtime. Owner steps, one after another:
  `tools/kill_switch.py off` (as `rl-apply`); `tools/killswitch_probe.py --expect disabled --profile
  tf-admin --save` (both tools must answer `agent disabled`); `tools/kill_switch.py on`;
  `tools/killswitch_probe.py --expect enabled --profile tf-admin --save` (`get_runbook` answers with an
  evidence ID; `get_evidence` is not called, it would send a command to the lab node).
  **Run by the owner on 2026-12-18, as listed: done.** Switched off (parameter version 2), both tools answered
  `{"error": "agent disabled", "retryable": false}` (`results/gateway/killswitch-2026-12-18-disabled.json`, 2 of 2);
  switched on (version 3) `get_runbook` answered with an evidence ID (`killswitch-2026-12-18-enabled.json`, 1 of 1).
  The parameter was `true` again at 17:01:51 local and was read as `true` afterwards. The time from `off` to the
  first refusal is not measured: the probe waited out the 10-second cache, as designed. The measured time through
  the runtime is the Brief 7 test.
- B7 is done as far as Brief 6 goes (identity proof 16 of 16, kill switch refused and restored).
- B8, documents (2026-12-18): `docs/adr/0005-tool-gateway-and-policy.md`; the README section "What the decision
  matrix shows" with the 23-row table, its live column and the footer sentence; `docs/agentcore-coverage.md`;
  `docs/understanding-check.md` (the five answers of the brief); the tagging exception (gateway targets and
  policies take no tags) in the README and the ADR. Not done: the optional cost per 1,000 tool calls with its
  date, and the SHOULD step (log method, path and User-Agent on 4xx and 5xx), which applies only to a tree with
  `app/`. The brief had no copy here: what `agentcore-coverage.md` and the understanding check should contain
  was taken from the project46 plan (sections 11 and 13), so the owner should read them against the brief.

State move of D7, prepared in branch `claude/state-move` (merge it only when the owner starts the move,
after Brief 6 is finished and brought over): `state_prefix` and the tag `Repo` become `project47`, the two
`backend.hcl.example` keys follow, and the golden files change in the state statements of `rl-apply`
and `rl-plan` (which now names the two keys instead of `*/terraform.tfstate`) and in the state denies of the two CI roles. Descriptions that name `project46`
stay, and so do the runbook URLs, because changing a description would update or replace the resource.
Owner's order: back up both state files; `terraform init -migrate-state` of `bootstrap/` as `tf-admin`;
`tools/apply.py bootstrap` (gives `rl-plan` and `rl-apply` the new keys); `init -migrate-state` of
`infra/`; `tools/apply.py infra --plan-only` must show only tag changes (and the parameter, if not yet
applied); apply; delete the old keys; archive `project46`.

---

## 3. Decisions fixed up front

### CI, repository, identities

| # | Topic | Decision | Why |
|---|---|---|---|
| D1 | AWS identity in CI | **GitHub OIDC, no stored credential** *(changed 2026-12-16)*. Two roles under `/rl/ci/`, defined in `bootstrap/` of this repository with templates and golden files like every Brief 6 role: `rl-ci-agent-plan` and `rl-ci-agent-deploy`. Trust as in Brief 5b (O2 there): `sts:AssumeRoleWithWebIdentity`, `StringEquals` only, `aud = sts.amazonaws.com`, `sub` with the numeric owner and repository IDs, `repo:pdobesh@354404008/project47@<repo id>:…`, one statement per subject:<br>- `rl-ci-agent-plan`: `…:pull_request` with `workflow = terraform`; `…:ref:refs/heads/main` with `job_workflow_ref` = `terraform.yml` or `release.yml` at `refs/heads/main`;<br>- `rl-ci-agent-deploy`: `…:environment:prod` with `job_workflow_ref` = `terraform.yml` or `release.yml` at `refs/heads/main` and `ref = refs/heads/main`.<br>`max_session_duration` 3600; role session name `gha-<run id>-<attempt>`, so CloudTrail leads to the run. Credentials come from `tools/oidc_env.sh` of Brief 5b, not from `aws-actions/configure-aws-credentials`. The provider is a data source. ADR 0007 records that it supersedes ADR 0001 of Brief 6 for the deploy of `infra-agent/` only. The name `rl-ci-agent` stays free for the evaluation runner of Brief 10. | Owner's choice of 2026-12-14 ("through Actions"), made when keys were the only way. With OIDC, GitHub stores no AWS credential, and the deploy role cannot be reached without the reviewed workflow file on `main` and the approval in `prod`. Brief 5b proved this trust with real tokens and negative tests. |
| D2 | Repository | Public `pdobesh/project47`. It starts as a copy of the final Brief 6 tree with a fresh history, as `project44` does with Brief 3: `CLAUDE.md`, `.claude/settings.json`, the security agent, `bootstrap/` with its templates and golden files, `infra/`, `gateway/`, `rl_common/`, `tools/`, both workflows. Ruleset `main-protection`, rebase merges, noreply commit address, English files. | Conventions of this series. |
| D3 | Who applies what | `bootstrap/` and `infra/` (the Brief 6 roots): the owner, locally, with `tools/apply.py` (`tf-admin`, `rl-apply`), as in Brief 6. CI never plans or applies them. `infra-agent/` and the zip upload: GitHub Actions on `main` only, after the owner approves the run in the environment `prod`, as `rl-ci-agent-deploy`. Claude writes code, opens and merges pull requests, and plans locally as `rl-plan` with `-lock=false`. It never approves a deployment. Break-glass, only if GitHub Actions is down: `tools/apply.py infra-agent` as `rl-apply`, and the next pipeline plan must show no change. | One path to production, with a plan the owner reads before approving. The CI role reaches the agent's resources only, never the gateways, the policy engine or IAM. |
| D4 | GitHub secrets and environment | One repository secret, `ACCOUNT_ID`: an identifier, not a credential. GitHub masks it in logs and does not give it to fork runs. No AWS secret and no repository variable. Environment `prod`: required reviewer = owner, `can_admins_bypass = false`, deployment branch `main` only. `id-token: write` only at job level, only in the jobs that assume a role. Those jobs skip fork pull requests and use only `actions/checkout`, `actions/setup-python` and (owner's decision of 2026-12-17, for the zip of `package.yml`) `actions/download-artifact` with `name` and `path` only, pinned by SHA (Brief 5b, T1). `pull_request_target` is never used. `agent.yml` and `package.yml` reference no secret. | The security gate of Brief 6 keeps blocking any secret named `AWS*`. It needs only the OIDC rules of Brief 5b's gate. |
| D5 | Account ID and plan files | The account ID is never in the repository or in public output. `ACCOUNT_ID` builds role ARNs and the bucket name. Terraform and AWS output go to files; only output of `tools/mask.py` (Brief 5b, plus Brief 6's masks for the gateway suffix and request IDs) is printed, posted or summarised. Saved plans go to `project47/plans/<sha>-<run id>-<attempt>.tfplan` in the state bucket, never to a GitHub artifact. The plan job publishes the file's SHA-256 as a job output; the apply job compares it before `terraform apply` and deletes the file after a successful apply (Brief 5b, S1 and S3). `release.json` holds the S3 key and version ID, never the bucket. | Any signed-in user can download artifacts of a public repository. `::add-mask::` covers the log only, not text sent through the API. |
| D6 | Claude's guard rails | `.claude/settings.json` of Brief 6 (denies `terraform apply`, `destroy`, `import`, `state` writes, `taint`, `tf-admin`, `rl-apply`, `apply.py`, `probe_ai`, reading AWS credentials) plus the profile `rl-operator`, and every `gh` call that approves a deployment (`pending_deployments`), sets a secret or variable, or changes repository, environment or ruleset settings. | The approval in `prod` and the operator's levers stay the owner's. |
| D7 | State and root modules | The roles and the gateway stack are in the Brief 6 states (`project46/bootstrap`, `project46/infra`). Two states must never manage the same resource (Brief 6, I4). When Brief 6 is finished, the owner moves both states to `project47/bootstrap` and `project47/infra` with `terraform init -migrate-state` (as `tf-admin`) and applies `bootstrap/` once with `state_prefix = "project47"` (the state statements of `rl-plan` and `rl-apply` follow). Then the owner deletes the old keys and archives the `project46` repository. The runtime gets its own root `infra-agent/` (state `project47/infra-agent/terraform.tfstate`). `infra/` publishes the live gateway URL as the parameter `/rl/agent/gateway-url`, and `infra-agent/` reads it with `data "aws_ssm_parameter"`. | One owner per resource. A separate root keeps a deploy or a rollback to the runtime and its endpoint: a fast plan, and no way for a rollback to touch the gateways or the policies. The CI plan role then reads one parameter instead of the whole `infra/` state. |
| D8 | Owner of `rl-operator` | `bootstrap/` creates `rl-operator`: trust = the owner's IAM user, `MaxSessionDuration` 3600, the statements of K2 and nothing else. The drills keep the roles of their own repositories, `project43-rl-operator` and `project44-rl-operator`. *(Owner decision S2 of 2026-12-21. The first version took a role `rl-operator` over from Brief 3 with an `import` block, but Briefs 3 and 4 gave their roles other names.)* | One state per role, and the role that calls the agent cannot start a drill. The agent repositories keep extending it (Briefs 8 to 10). |

### Agent

| # | Topic | Decision | Why |
|---|---|---|---|
| A1 | Python | 3.13 for the agent, its tests and the Runtime (`PYTHON_3_13`). Brief 6 keeps 3.12 for the Lambda functions and `.python-version`; `rl_common` tests run on both versions. | Tests run on the version that runs in production. `rl_common` is in the zip and in the Lambda package. |
| A2 | Model | `BedrockModel(model_id="amazon.nova-lite-v1:0", region_name="eu-north-1", temperature=0, max_tokens=800, streaming=False)`. Model ID and Region come from `RL_MODEL_ID` and `RL_REGION`; a missing variable is an error, never a fallback. `agent/local.py` selects the profile through `AWS_PROFILE`, not through a boto3 session, because `BedrockModel` refuses `region_name` together with `boto_session`. The read timeout of the Bedrock client is set below the wall-clock limit (the default is 120 s). A unit test checks that every argument is set and that the Region is `eu-north-1`. | Strands 1.69.0 defaults: model `global.anthropic.claude-sonnet-4-6`, Region fallback `us-west-2`, `streaming=True`. |
| A3 | One core, two entry points | `agent/core.py: run_triage(alert, tools, model, limits, recorder) → result`. `agent/local.py` (Brief 6 A7, profile `rl-triage`, cases gateway, `source = "case:<id>"`) and `agent/runtime_app.py` (role `rl-agent`, live gateway, `source = "live"`) only build the arguments; the code writes `source` into every call, over whatever the model sent (Brief 6, S3). A contract test sends the same fake model through both and compares the output. | "The local run and the Runtime run return the same contract." |
| A4 | Limits | Model turns 6 and total tokens 40 000 (the Brief 5 value; the brief gives no number) with the built-in run limits: `agent(prompt, limits={"turns": 6, "total_tokens": 40000, "structured_output_attempts": 2})`; the result's `stop_reason` is `limit_turns` or `limit_total_tokens`. Tool calls 8 and the loop detector (same tool, same canonical JSON arguments, third time) in one `BeforeToolCallEvent` hook (`from strands.hooks import BeforeToolCallEvent`): it sets `event.cancel_tool` and stops the run with `agent.cancel()`. Wall clock 90 s: a timer that calls `agent.cancel()`, plus the client read timeout. Reason codes: `limit_turns`, `limit_total_tokens`, `limit_tool_calls`, `loop_detected`, `limit_wall_clock`. | Every limit ends the run as `escalate` with its reason. The built-in limits are checked before each turn, so the token limit is soft: a run can pass it by one turn, bounded by `max_tokens` and the evidence truncation. The Runtime's `max_lifetime` of 900 s is the last wall behind the code. |
| A5 | Fail closed | The final answer comes from `structured_output_model=` and `result.structured_output` (`Agent.structured_output()` is deprecated). `StructuredOutputException`, schema error, policy violation, unknown tool, any limit, `agent disabled` from a tool → `escalate` with a reason. The raw proposal is kept in the record. A malformed tool call from Nova Lite is validated, gets one repair turn, then escalates; the event is counted (`malformed_tool_calls`). An answer whose `revert_commit` is not a full commit hash is such a call. Nothing else is ever repaired. | Brief, steps 3 and 4 and the Nova Lite pitfall. |
| A6 | Tools | The tool manifest is Brief 6's: `gateway/tools.schema.json` and the `rl-agent` rows of `gateway/tests/expected_tools.yaml`. The agent passes to the model only the tools listed there for the gateway it uses; anything else the gateway offers is dropped and logged. The connection is Brief 6's `agent/mcp_client.py` (SigV4, URL check, `legacy` mode, 403 hook), handed to Strands as its MCP transport; if Strands cannot take that client, the two tools are plain `@tool` functions over it. A5 decides with a test against a fake gateway. `tool_manifest_hash` in `release.json` is the hash of both files. | The agent still only reads; a new gateway tool must not appear in a running version by itself. |
| A7 | Recording | `results/agent/<run id>/`: `responses/turn<k>.json` (raw model responses, redacted), `evidence.json` (the evidence IDs, SHA-256 as in Brief 6 S2), `proposal.json`, `meta.json`. The evidence texts are not copied: the live tool already stores each one as `live/<sha256>.txt` in the evidence bucket. On the Runtime the record travels back in the response and `tools/triage.py` writes it; the microVM disk is gone after the session. | Brief 10 replays these files and finds the texts by ID. No new permission for `rl-agent` (no S3 write). |
| A8 | Request modes | `runtime_app.py` accepts `{"mode": "triage", "alert": …}`, `{"mode": "info"}` (returns the release data, no model call) and `{"mode": "selfcheck"}` (no model call). `selfcheck` runs rows 17–22 of the Brief 6 decision matrix as `rl-agent`; only in this mode does the code take `source` from the row. It reads the decision from the response (an error body from the function counts as "passed IAM and Cedar", a policy denial as deny) and returns rows in the format of Brief 6's `results/gateway/matrix-<date>.json`. | `info` lets the rollback test measure without tokens and without the node; it is not the service's own `GET /ping`. `rl-agent` trusts only the AgentCore service, so its matrix rows can run only inside the runtime. Without a node, row 19 ends in `no_target` after Cedar allowed it, and the record says so. |
| A9 | Hashes | Text files are hashed after CRLF → LF normalisation in one function in `rl_common`. `.gitattributes` forces `eol=lf` for prompts, policy and manifest. A test hashes a CRLF copy and expects the same value. | The prompt hash must not differ between Windows and Linux. |
| A10 | Nothing per run at import time | Importing `runtime_app` creates no AWS client, no MCP connection, no run ID, no timestamp and no random value. All of it is built inside the request handler. A test imports the module with `boto3`, `uuid` and the clock patched and expects no call. | On V2 the state at the first passing health check is the snapshot every session starts from. Every session is its own microVM anyway, so a cache across sessions never works. |

### Packaging

| # | Topic | Decision | Why |
|---|---|---|---|
| P1 | Lock files | Brief 6's `requirements-agent.in` (`mcp-proxy-for-aws` 2.0.1, `mcp` 2.3.0, `fastmcp`, `httpx2`, `boto3`) gains `strands-agents`, `bedrock-agentcore` and `aws-opentelemetry-distro`. Install plain `bedrock-agentcore`, not its `[strands-agents]` extra. Two hash-locked files are compiled from it with `uv pip compile --generate-hashes`, because `pip-compile` cannot target another platform:<br>- `requirements-agent.txt` for the laptop and CI (Python 3.13, universal; it replaces Brief 6's 3.12 lock);<br>- `agent/requirements-runtime.lock` for the zip (`--python-version 3.13 --python-platform aarch64-manylinux2014 --only-binary=:all:`).<br>A resolver dry run comes first, and the pull request names the versions chosen. Never `--no-deps`. | Brief, step 1. On PyPI on 2026-12-14: strands-agents 1.69.0 (`mcp >= 1.23.0, < 2.4`), bedrock-agentcore 1.30.0 (its extra pins `mcp < 2`), aws-opentelemetry-distro 0.24.0 (OpenTelemetry API and SDK pinned to 1.45.2). Brief 6 already pins `mcp` 2.3.0, the only line the full set resolves with. |
| P2 | Build | `tools/package_agent.py`, Linux only (it exits on Windows). `uv pip install --require-hashes --python-platform aarch64-manylinux2014 --python-version 3.13 --only-binary=:all: --target build/ -r agent/requirements.lock`, then the agent code, `rl_common` and the prompt files. Entries sorted, fixed timestamps, files 644, directories 755. Two builds of the same commit give the same SHA-256. | Brief, step 8. A reproducible zip makes "the zip that CI tested is the zip in S3" checkable. |
| P3 | Where it is built | One reusable workflow `package.yml` (`on: workflow_call`) on `ubuntu-24.04-arm`: build, zip content test, unpack and `import runtime_app` with Python 3.13 on arm64, build twice and compare hashes, upload the zip and `release.draft.json` (everything of `release.json` except the S3 version ID) as a workflow artifact. `agent.yml` calls it on every pull request, `release.yml` on `main`. WSL is the fallback for local builds. `uv` is installed with `pip --require-hashes`. | The import on arm64 is the cheapest proof that the wheels fit before the service rejects them. One build definition for test and release. |
| P4 | Upload and `release.json` | `release.yml`, job `publish` (environment `prod`, `rl-ci-agent-deploy` through OIDC): checks the zip against `release.draft.json`; if the newest S3 version of the key already has the same SHA-256, it reuses that version; otherwise `put-object` with `--checksum-algorithm SHA256` and the expected checksum, so S3 rejects a corrupted upload. It writes `release.json` (version, git SHA, zip SHA-256, S3 key, S3 version ID, prompt hash, tool manifest hash, policy hash, model ID, run ID) as the artifact `release-json` and into the job summary. `tools/release_pr.py <run id>` (Claude or the owner) downloads it, commits `agent/release.json` on a branch `release/<version>` and opens the pull request. | The version ID exists only after the upload. A pull request opened with the owner's token triggers the plan workflow; one opened with `GITHUB_TOKEN` would not, and it would need the setting that lets Actions create pull requests. Git history keeps every release, which Brief 10 needs. |

### Terraform and Runtime

| # | Topic | Decision | Why |
|---|---|---|---|
| T1 | Layout | Module `infra/modules/agent-runtime`, root `infra-agent/`. State in the shared bucket, key `project47/infra-agent/terraform.tfstate`, `use_lockfile`. In CI the bucket name is passed as `-backend-config` built from `ACCOUNT_ID`; locally it is in the gitignored `backend.hcl`. Terraform 1.17, AWS provider `>= 6.75.0, < 7.0`, lock file with hashes for `windows_amd64` and `linux_amd64`. Non-secret inputs (`live_version`, `platform_version`) are committed in `infra-agent/agent.auto.tfvars`. The live gateway URL comes from `/rl/agent/gateway-url` (D7), the bucket name is built from the account ID, and the kill switch name is fixed. | Conventions of this series. CI and the laptop read the same committed inputs, and nothing is copied by hand from Brief 6. |
| T2 | Runtime | `agent_runtime_name = "rl_agent"`, `role_arn` of `rl-agent`, `runtime = "PYTHON_3_13"`, `platform_version` (`V1` or `V2`) from a variable **without default**, artifact from `release.json` (`prefix` = the full S3 key, `version_id`), `network_mode = "PUBLIC"`, no `authorizer_configuration` block, environment `RL_GATEWAY_URL` (the live gateway), `RL_CASES_GATEWAY_URL` (the cases gateway, read by `selfcheck` only; owner decision 2026-12-18, A8), `RL_MODEL_ID`, `RL_REGION`, `RL_RELEASE`, `RL_PROMPT_HASH`, `UNIFIED_TRACES_DESTINATION_ENABLED=false` (O1). Tags as in Brief 6: `Project = aws-reliability-lab`, `Repo = project47`, `ManagedBy = infra-agent`. | Brief, step 9. Without the block, inbound authentication is IAM SigV4. The provider updates the runtime only when the configuration changes, so a new zip under the same key is noticed only through its version ID. Environment variables are limited to 4 KB in total. |
| T3 | Lifecycle | `lifecycle_configuration = [{ idle_runtime_session_timeout = 300, max_lifetime = 900 }]`. A `terraform test` asserts both numbers. If a newer provider takes a single object, as the brief writes it, the form changes together with the provider pin and the test stays. | Provider 6.75.0 defines a list of object (checked with `terraform validate`). The service defaults are 15 minutes and 8 hours. |
| T4 | Zip integrity | `data "aws_s3_object"` with the version ID and `checksum_mode = "ENABLED"`; a precondition compares its SHA-256 with `release.json`. | The apply fails if the object in S3 is not the released zip. |
| T5 | Endpoint | `aws_bedrockagentcore_agent_runtime_endpoint` `live` with `agent_runtime_version = var.live_version`, a committed variable (`"1"` at first). It is never wired to the runtime's computed version. | That wiring would make `live` follow the newest version, which is what `DEFAULT` does. |
| T6 | Deploy and rollback | Deploy: (1) code pull request merged → `release.yml` builds, the owner approves, `publish` uploads; (2) release pull request with the new `release.json` → plan comment shows an in-place update of the runtime only → merge → owner approves → apply: version N exists, `live` stays; (3) pull request `live_version = "N"` → plan shows the endpoint only → merge → approve → apply. Rollback is step 3 with the old number. Any change of the runtime (zip, environment, lifecycle) creates a new version and needs a step 3. No `workflow_dispatch` input for the version: it would make AWS differ from `main`. | Immutable versions (numbered `1`, `2`, …; quota 1 000 per runtime), pinned endpoint, rollback that touches one resource. A session keeps the code it started with, so every check after a move uses a new session. |
| T7 | Operator scope | `rl-operator` may call `InvokeAgentRuntime` and `StopRuntimeSession` on the runtime ARN and on the ARN of the endpoint `live` only. A test in Session B invokes `DEFAULT` and expects `AccessDenied`. | The service checks both ARNs. "The tools do not use `DEFAULT`" becomes a rule IAM enforces. If the brief's "endpoint ARNs" must include `DEFAULT`, widen it and drop the test. |
| T8 | Sessions | One session per triage. Session ID `rl-triage-<run id>-<uuid4 hex>` (more than 33 characters). `tools/triage.py` calls `StopRuntimeSession` in `finally` and appends the session to `results/agent/sessions.jsonl`. `tools/stop_sessions.py` stops everything in that ledger that is not marked stopped. | An idle session bills memory until the idle timeout. The ledger is the proof for "no session is running". |

### Kill switch, telemetry, cost

| # | Topic | Decision | Why |
|---|---|---|---|
| K1 | Kill switch | The parameter `/rl/agent/enabled` and its enforcement belong to the live tool of Brief 6 (read on every call, cache at most 10 s, read error = disabled). `tools/agent_switch.py` (`on`, `off`, `status`; the brief's name) replaces Brief 6's `tools/kill_switch.py` and writes the parameter with profile `rl-operator`. The agent maps the tool answer `agent disabled` (error code from `rl_common/errors.py`) to `escalate` with reason `agent_disabled`. `tools/triage.py` does not check the switch itself. | A switch the agent checks can be ignored by the agent. The test must measure the real path. The expected switch-to-refusal time is up to 10 s of cache plus the next tool call. |
| K2 | Role `rl-operator` | The role of D8. Its statements: `bedrock-agentcore:InvokeAgentRuntime` and `StopRuntimeSession` on the runtime ARN and the `live` endpoint ARN (T7); `ssm:GetParameter` and `ssm:PutParameter` on `parameter/rl/agent/enabled`. Nothing else. Claude never uses the profile. | It spends money and reaches the node through the live gateway, so it is the owner's identity, not Claude's. |
| O1 | Traces | Entry point `["opentelemetry-instrument", "runtime_app.py"]`, `aws-opentelemetry-distro` 0.18.0 or newer in the zip. No exporter variables: the Runtime injects them. `UNIFIED_TRACES_DESTINATION_ENABLED=false`, so the spans go to `aws/spans`, where Brief 6 already reads the gateway spans and the policy decisions. Spans `invoke_agent` and `execute_tool` carry token usage, agent version and prompt hash. | SHOULD. One trace then shows the agent, the gateway and the policy decision in one place. The per-agent span stream would need `logs:PutResourcePolicy` on `rl-agent`; Brief 6 keeps resource policies in `bootstrap/`. Transaction Search comes from Brief 6 B1. |
| O2 | No evidence text | Content capture off in the instrumentation settings, plus a span processor with an **allow-list** of attribute names; everything else is dropped. A canary string sits in one evidence file. Unit test with the in-memory exporter; live search in the Runtime log group (all streams), in `aws/spans` and in the log of the live gateway, which leaves out the message bodies from step 13 on. The log of the cases gateway keeps them: recorded evidence, public in this repository. | An allow-list survives a library update that adds a new content attribute; a deny-list does not. |
| O3 | Metrics | One JSON log line per run (`tokens_total`, `tool_errors`, `escalated`, `limit`, `agent_version`). Terraform creates the log group `/aws/bedrock-agentcore/runtimes/<runtime id>-live` with 14 days retention, so it exists before the first invocation. Three `aws_cloudwatch_log_metric_filter` on it → namespace `RL/Agent`, no dimensions. One alarm on the token sum per 5 minutes. | The role may write metrics only to `bedrock-agentcore`; metric filters need no `PutMetricData`. No case ID as a dimension. |
| C1 | Cost | Model cost = tokens from the run records × `pricing.json` with its publication date. Runtime, gateway and CloudWatch are listed apart from the bill; EC2 is excluded. Billing data lags a day, so the README names the date it was read. | README footer of the brief. |

---

## 4. Prerequisites and owner-only tasks

The AI never does these.

### Before Session A
- [ ] Put `reference-agentcore.md` into the repository root. Claude reads it before any code and reports every point where it disagrees with this plan.
- [ ] Decide when Session A starts: now, on a copy of `project46` at a named commit, or after Brief 6 is finished (section 2, "Order").
- [ ] Create the public repository `pdobesh/project47` with the `project45` settings: ruleset `main-protection`, read-only `GITHUB_TOKEN`, Actions may not create or approve pull requests, secret scanning and push protection, fork runs need approval, SHA pinning required. Actions allow-list: GitHub-owned actions and `hashicorp/setup-terraform@*` (jobs without AWS only, as in Brief 6). No `aws-actions/*`.
- [ ] Set the repository secret `ACCOUNT_ID`, the only secret.
- [ ] Create the environment `prod`: required reviewer = owner, admins cannot bypass, deployment branches `main` only, wait timer 0.
- [ ] Recommended, from the security review of 2026-12-16: clean up the leftovers of the private repository `aws_devops`. These are three IAM users under `/ci/` (`gha-plan`, `gha-apply`, `gha-push`), each with an active access key stored as a GitHub secret. Its environments have no required reviewer, admins can bypass them, and `allowed_actions` is `all`. `gha-apply` assumes `github-actions-apply` with `AdministratorAccess`, which reaches around every `rl-*` role. Its key was last used on 2026-11-19. `gha-plan` (`ReadOnlyAccess`, so it reads every state file in the shared bucket) is still used every night by the scheduled `terraform-drift` workflow.
  - [x] 2026-12-16, owner's choice: `aws_devops` moved to OIDC (its pull request 7). Its three roles trust only GitHub OIDC tokens with exact claims; the users `gha-*` and their keys are deleted. The plan check of the pull request and a manual drift run on `main` logged in through OIDC.
  - [ ] Delete the six `AWS_*` secrets in `aws_devops` (repository, environments `production` and `ecr-push`). They no longer open anything, because the keys are deleted.
  - [ ] Decide on `github-actions-apply` (`AdministratorAccess`): anyone who can push to `main` of `aws_devops` still reaches it, because a private repository on the Free plan cannot require a reviewer. Delete it if `cviceni/04` and `cviceni/07` are finished.
  - [ ] Optional: `cviceni/04` and `cviceni/07` are not deployed (their plans create everything), so the nightly drift job comments on issues 5 and 6 every day. Remove them from the drift matrix, or archive the repository.

### Before Session B
- [ ] Brief 6 finished: live gateway, `rl-agent`, kill switch parameter, Transaction Search.
- [ ] State move of D7 done (`project47/bootstrap`, `project47/infra`), old state keys deleted, `project46` archived. *(2026-12-17: both states are under `project47/...` and the old keys are deleted; backups are kept by the owner. Open: archive `project46`.)*
- [ ] Briefs 3 and 4 finished: the node starts with `tools/session.py`, `tools/drill.py` raises the three alerts, and the node tag matches the target of the live tool (section 2).
- [x] Create `rl-operator` (D8) through `project48` and add its profile to `~/.aws/config`. *(Role applied on 2026-12-21, profile added on 2026-12-22.)*
- [x] Apply the permissions pull request locally: `python tools/apply.py bootstrap` (as `tf-admin`). It creates `rl-ci-agent-plan` and `rl-ci-agent-deploy` and changes `rl-apply`, `rl-plan`, `rl-agent` and `rl-operator`. Then `tools/apply.py infra` for the parameter `/rl/agent/gateway-url`. *(Done 2026-12-17: both roles exist, the parameter exists, and the plan of `bootstrap/` shows no changes.)*
- [x] Approve the first `release.yml` run (publish of the first zip); Claude opens the release pull request. *(Run 50137894802 published on 2026-12-18; release pull request 22. Superseded by run 50310283467, see "Status on 2026-12-22".)*
- [x] Choose the platform version (`V1` or `V2`) from the reference; Claude writes it into `infra-agent/agent.auto.tfvars` in a pull request. *(Owner chose `V1` on 2026-12-17.)*
- [ ] Check the credit left (Billing → Credits) and that the Bedrock budget still sends e-mail.

### In Session B (brief, "Steps for the owner")
- [ ] Read each plan comment and approve each apply of `infra-agent/` in the environment `prod`.
- [ ] Run the six live drills, the rollback test and the kill switch test.
- [ ] Open three traces in the CloudWatch console. Write two sentences on each failure.

### When the lab ends
- [ ] Destroy `infra-agent/` (`tools/apply.py infra-agent --allow-destroy`), then remove `rl-ci-agent-plan` and `rl-ci-agent-deploy` with a bootstrap apply. The OIDC provider stays: it belongs to `projekt41`.

---

## 5. Repository layout (new or changed for Brief 7)

```
.
├── .github/workflows/
│   ├── agent.yml                # PR + main: pytest on 3.13, calls package.yml. No AWS.
│   ├── package.yml              # workflow_call, arm64: build, zip test, import, double build. No AWS.
│   ├── terraform.yml            # check (no AWS) → plan (rl-ci-agent-plan) → apply (env prod, rl-ci-agent-deploy)
│   ├── python.yml               # from Brief 6: rl_common, gateway, tools tests on 3.12 and 3.13
│   └── release.yml              # main: package.yml → publish (env prod, rl-ci-agent-deploy) → release-json
├── bootstrap/                   # from Brief 6; roles.tf gains rl-ci-agent-plan, rl-ci-agent-deploy; rl-operator (D8)
│   │                            # + ci.tf: data source of the OIDC provider, trust documents (D1)
│   ├── policies/                # + rl-ci-agent-*.json.tftpl, rl-operator; rl-apply, rl-agent, rl-plan changed
│   └── tests/golden/            # one golden file per role, as in Brief 6
├── infra/
│   ├── modules/agent-runtime/   # main.tf variables.tf outputs.tf observability.tf tests/
│   └── (Brief 6 root: main.tf, modules/tool-gateway/, tests/)
├── infra-agent/                 # root: backend.tf main.tf variables.tf agent.auto.tfvars (live_version, …)
├── agent/
│   ├── core.py                  # run_triage(): the one core
│   ├── model.py                 # BedrockModel, every argument explicit
│   ├── limits.py                # run limits, BeforeToolCallEvent hook, wall clock
│   ├── output.py                # structured output (rl_common v2), output policy, fail closed
│   ├── tools.py                 # Brief 6's mcp_client.py as Strands tools, manifest allow-list
│   ├── recording.py             # raw responses and evidence IDs, redacted
│   ├── telemetry.py             # allow-list span processor, JSON log line
│   ├── local.py                 # entry point: profile rl-triage, cases gateway
│   ├── runtime_app.py           # entry point: BedrockAgentCoreApp, modes triage | info | selfcheck
│   ├── prompts/                 # LF line endings
│   ├── requirements-runtime.lock  # arm64 zip; requirements-agent.in/.txt stay at the root (P1)
│   ├── release.json             # from the release.yml artifact, committed by tools/release_pr.py
│   └── tests/                   # fake models, limits, contract, zip, telemetry canary
├── rl_common/                   # from Brief 6: schema 2, policy table, evidence IDs, errors, redaction
├── gateway/  infra/  agent/local.py  # from Brief 6
├── tools/
│   ├── apply.py  update_golden.py  check_golden.py   # from Brief 6; apply.py learns infra-agent
│   ├── package_agent.py  release_pr.py
│   ├── oidc_env.sh  mask.py  install_terraform.sh  check_workflows.py   # from Brief 5b
│   ├── triage.py  agent_switch.py  stop_sessions.py
│   ├── rollback_test.py  killswitch_test.py  cost_report.py
│   └── drill.py                 # + --with-agent
├── results/agent/<run id>/      # responses/ evidence.json proposal.json meta.json
├── results/agent/sessions.jsonl
├── runbooks/agent-degraded.md
├── docs/adr/0006-strands-on-runtime.md
├── reference-agentcore.md       # from the owner
└── PLAN.md  README.md  CLAUDE.md
```

Workflows:

| Workflow, job | Trigger | AWS identity | What it does |
|---|---|---|---|
| `agent.yml`, `test` | pull request and `main`, paths `agent/**` (without `release.json`), `rl_common/**`, `tools/**` | none | `ubuntu-24.04`, Python 3.13. Lock is current (`uv pip compile` gives no diff). A step fails if any `AWS_*` variable is set. `pytest`: fake-model tests, limit tests, contract test, telemetry canary; a fixture fails the test on any network connection. |
| `agent.yml`, `package` | same | none | Calls `package.yml`: artifact `agent-zip` with `release.draft.json`. |
| `terraform.yml`, `check` | pull request and `main`, paths `bootstrap/**`, `infra/**`, `agent/release.json` | none | `fmt -check`, `init -backend=false -lockfile=readonly`, `validate`, `terraform test` with a mocked provider, for `bootstrap`, the module and `infra-agent/`. |
| `terraform.yml`, `plan` | after `check`; `infra-agent/` only; pull requests from this repository and `main` | `rl-ci-agent-plan` (OIDC) | `plan -detailed-exitcode -out=<file>`. Pull request: masked plan as the one plan comment (`pull-requests: write` for this job only); the plan file is not kept. `main`: plan file to `project47/plans/…` in S3, its SHA-256 and key as job outputs (D5). Masked plan in the job summary. |
| `terraform.yml`, `apply` | `main` only, after `plan`, only when the plan has changes | environment `prod` (owner approves) → `rl-ci-agent-deploy` (OIDC) | Downloads the plan file, compares its SHA-256 with the plan job's output, writes `apply_started_at` (UTC) into the job summary, runs `terraform apply <file>`, deletes the file. |
| `release.yml`, `package` | push to `main`, paths `agent/**` without `agent/release.json`, `rl_common/**`, `tools/package_agent.py`; `workflow_dispatch` | none | Calls `package.yml`. |
| `release.yml`, `publish` | after `package` | environment `prod` (owner approves) → `rl-ci-agent-deploy` (OIDC) | Decision P4: upload or reuse, artifact `release-json`, summary with the zip SHA-256 and the command for `tools/release_pr.py`. |

Every action is pinned by commit SHA. Default `permissions: contents: read`; `id-token: write` only
on the `plan`, `apply` and `publish` jobs. Those jobs run only `actions/checkout`,
`actions/setup-python` and, in `publish`, `actions/download-artifact` (`name` and `path` only: the zip of
the same run's `package.yml`, whose SHA-256 `publish` compares with its `zip_sha256` output), install Terraform with `tools/install_terraform.sh` and print only
`tools/mask.py` output; `tools/check_workflows.py` (Brief 5b, run by `python.yml`) enforces it.
`terraform.yml` plan and apply share `concurrency: terraform-agent` without cancelling, so two runs
never race on the state, and a saved plan that went stale fails instead of applying. `set -x` is
never used in a job that holds credentials.

---

## 6. Phases

Each phase ends with a checkpoint that must pass before the next one starts.

### Phase 0 — Prerequisites and skeleton (about 1 hour)
Section 4, "Before Session A". Copy the Brief 6 tree into `C:\pokusy\project47` (the final one, or
a named commit, section 2), `git init` with the noreply identity, this file. Change in the copy:
`Repo = project47` in the tags, `state_prefix = "project47"` in `bootstrap/roles.tf` (golden files
follow), `CLAUDE.md` (project name; Brief 7 rules: the agent gets no write tool, nothing reaches
telemetry that is not on the allow-list, never build the zip in PowerShell, `rl-operator` and the
CI roles are never used by Claude), `.claude/settings.json` (D6), `.gitattributes` (`eol=lf` for
prompts). Also: ADR 0007 (OIDC for the deploy of `infra-agent/`, superseding ADR 0001 there);
`CLAUDE.md` section AWS rewritten after D1, D4 and D5; `tools/oidc_env.sh`, `mask.py`,
`install_terraform.sh` and `check_workflows.py` from Brief 5b; the security agent gets the OIDC
rules of Brief 5b's agent (which workflow may assume which role, `id-token: write` only on those
jobs, `ACCOUNT_ID` the only secret, no `pull_request_target`, no token or secret printed, no
`set -x`) and keeps blocking any secret named `AWS*`. `agent.yml` and the `check` job of
`terraform.yml`. The jobs that assume a role are written in Session A and merged in B1, once the
roles exist. The state move of D7 waits for the end of Brief 6.

Done differently on 2026-12-16, because the copy was taken before Brief 6 ended:
- `bootstrap/`, `infra/`, `gateway/` and `tools/` keep the name `project46` (state keys, tags, runbook
  URLs) until the state move, so the later Brief 6 commits apply without conflicts. `CLAUDE.md` and
  the README head say `project47` now.
- The security agent already has the OIDC rules of Brief 5b's agent, but they apply only once
  ADR 0007 is `accepted`. The owner accepted it on 2026-12-17; no job assumes a role yet. Until the
  first one (B1) is merged, the Brief 6 rule holds: no AWS access from CI. The agent also checks the
  account context (its section F): IAM users with access keys, the roles they can assume, OIDC
  trusts, and AWS secrets in the owner's other repositories. Its first run, on 2026-12-16 before
  the repository existed, found nothing in the tree or the history, and its warnings are the
  `aws_devops` leftovers in section 4.
- `uv` and Python 3.13 are installed by Claude into the gitignored folder `.tools/` of this
  repository, not system-wide: `uv` from a hash-pinned requirements file, Python 3.13 by
  `uv python install` with `UV_PYTHON_INSTALL_DIR=.tools/python`.

**Checkpoint:** the repository exists with the ruleset and the environment `prod`; the first pull
request is merged; `python.yml`, `agent.yml` and `terraform.yml` are green; Claude has read
`reference-agentcore.md` and listed the differences. After the state move: `terraform plan
-lock=false` of `bootstrap/` and `infra/` as `rl-plan` shows only the tag and `state_prefix`
changes.

### Session A — the agent as code (about 5 hours, no apply)

**A0. Permissions pull request (`bootstrap/`).** The Brief 6 way: one template per role in
`bootstrap/policies/<role>.json.tftpl`, golden files rewritten with `tools/update_golden.py` in the
same pull request, `terraform test` (golden files, wildcard rules, `s3:ResourceAccount` on every S3
statement, `"*"` only for the listed actions with `aws:RequestedRegion`), then `tools/check_golden.py`
(Access Analyzer validation and the policy simulator, with `aws:RequestedRegion = eu-north-1`).
Resources use the name pattern `runtime/rl_agent-*`, because the runtime ID is the name plus
ten random characters and does not exist yet. ARN formats: `…:runtime/<id>` and
`…:runtime/<id>/runtime-endpoint/<name>`. The zip key is `rl-artifacts-<account>-eu-north-1/agent/*`.
- `rl-apply`, AgentCore: `CreateAgentRuntime`, `UpdateAgentRuntime`, `DeleteAgentRuntime`, `GetAgentRuntime`, `ListAgentRuntimeVersions`, `CreateAgentRuntimeEndpoint` (also needed by the create call itself, for `DEFAULT`), `UpdateAgentRuntimeEndpoint`, `DeleteAgentRuntimeEndpoint`, `GetAgentRuntimeEndpoint`, `ListAgentRuntimeEndpoints`, `DeleteWorkloadIdentity` (needed by the delete call; on `workload-identity-directory/default/workload-identity/rl_agent-*`), `TagResource`, `UntagResource`, `ListTagsForResource`, on `runtime/rl_agent-*`. `ListAgentRuntimes` has no resource type: `"*"` with `aws:RequestedRegion`, added to the test's list. `CreateAgentRuntime` gets the same tag condition as `CreateGateway` in Brief 6, if the service authorization reference lists no resource type for it. Expected from Brief 6's pull requests 12 and 13: `TagResource` on the create-time placeholder `runtime/${*}` with the conditions of `AgentCoreTagNewGateway`, and `CreateWorkloadIdentity` on `workload-identity-directory/default` and `…/workload-identity/rl_agent-*`. If the first apply shows that one is not needed, a later pull request removes it.
- `rl-apply`, other services: `iam:PassRole` is already there (`role/rl/*` to `bedrock-agentcore.amazonaws.com`), no change. `s3:GetObject` **and `s3:GetObjectVersion`** on `agent/*` (the artifact is addressed by version ID), `s3:PutObject` on `agent/*` (upload). `iam:CreateServiceLinkedRole` on `role/aws-service-role/runtime-identity.bedrock-agentcore.amazonaws.com/AWSServiceRoleForBedrockAgentCoreRuntimeIdentity` with `iam:AWSServiceName` set to that service: the one IAM write besides `PassRole`, and `policies/README.md` says why. State: the key `project47/infra-agent/terraform.tfstate` and its lock, like `infra/`. SSM: `PutParameter`, `DeleteParameter`, tagging on `parameter/rl/agent/gateway-url` (D7, written by `infra/`) and on `parameter/rl/agent/cases-gateway-url` (2026-12-18, for `selfcheck`). SHOULD part: the log group `/aws/bedrock-agentcore/runtimes/rl_agent-*`, its metric filters, one alarm name.
- `rl-agent` (written in Brief 6 B1): adds `s3:GetObject` and `s3:GetObjectVersion` on `agent/*`. Check that its log statements cover `CreateLogGroup`, `DescribeLogStreams`, `DescribeLogGroups` besides stream and events, and the four X-Ray write and sampling actions; add what is missing. No `logs:PutResourcePolicy` (O1). No `InvokeModelWithResponseStream`, because streaming is off. Its trust stays as Brief 6 wrote it.
- `rl-plan`: reads what `infra-agent/` refreshes: `GetAgentRuntime`, `GetAgentRuntimeEndpoint`, `ListAgentRuntimeVersions`, `ListAgentRuntimeEndpoints`, `ListTagsForResource` on `runtime/rl_agent-*`; `s3:GetObject` and `s3:GetObjectVersion` on `agent/*` (the data source reads the object's checksum); `logs:DescribeMetricFilters` and `logs:ListTagsForResource` on the runtime group; `cloudwatch:DescribeAlarms` and `ListTagsForResource` on the one alarm. `ssm:GetParameter` on `/rl/agent/gateway-url` and `/rl/agent/cases-gateway-url`. Its state read already covers `${state_prefix}/*/terraform.tfstate`.
- `rl-operator` (K2): its agent statements are written here as a template part, and applied with the role itself (D8, step 8 of the status section).
- `rl-ci-agent-deploy` (new, `/rl/ci/`, D1): the agent statements of `rl-apply`: runtime, endpoint, workload identity, the placeholder tag, `iam:PassRole` on `role/rl/rl-agent` only (to `bedrock-agentcore.amazonaws.com`), zip read and upload, the SHOULD log group, filters and alarm, the service-linked role. Plus the state key `project47/infra-agent/terraform.tfstate` and its lock, `GetObject` and `DeleteObject` on `project47/plans/*`, and `ssm:GetParameter` on `/rl/agent/gateway-url`. Explicit denies as in Brief 5b: every IAM action except `Get*` and `List*` on `role/rl/ci/*` and on the OIDC provider; any S3 action on the state keys of `bootstrap/` and `infra/`; `s3:BypassGovernanceRetention`.
- `rl-ci-agent-plan` (new, `/rl/ci/`, D1): the read statements of `rl-plan` for `infra-agent/` only; `GetObject` on the `infra-agent` state key; `Get`, `Put` and `DeleteObject` on its lock (a CI plan takes the lock); `PutObject` on `project47/plans/*`; `ssm:GetParameter` on `/rl/agent/gateway-url`; the same denies. Unlike `rl-plan`, it cannot read the other state keys.
- `terraform test` additions: `rl-agent` has no AgentCore control-plane action; the agent statements of `rl-apply` and `rl-ci-agent-deploy` are identical; each CI trust has only `StringEquals` on `aud`, `sub` and `job_workflow_ref` as in D1, and the deploy trust names the environment `prod`; nothing outside `rl-apply` and `rl-ci-agent-deploy` can create a service-linked role; the agent part of `rl-operator` names `live` only and one parameter.
- The `check_golden.py` table (allowed and denied pairs) goes into the pull request.

A0 written on 2026-12-17 (branch `a0-runtime-permissions`), after Brief 6 A7, B1 and B2 were brought
over (pull request 5). Differences from the list above:
- **Runtime name `rl_agent`**, not `rl_triage_agent` (owner, 2026-12-16): Brief 6 B1 already applied
  `rl-agent` with the trust `runtime/rl_agent-*` (`var.agent_runtime_name`). Every pattern uses
  `${agent_runtime}`; T2 and `infra-agent/` take the same name. The zip key is `agent/agent.zip`, as A8
  builds it.
- **One managed policy** (owner, 2026-12-16): `rl-apply` with the agent statements inline came to 10,299
  characters; IAM allows 10,240 for all inline policies of a role together. The agent statements are
  therefore the customer managed policy `policy/rl/rl-agent-stack`, made of
  `bootstrap/policies/parts/agent-stack.json.tftpl` and attached to `rl-apply` and
  `rl-ci-agent-deploy`: "identical in both roles" holds by construction. CLAUDE.md names it as the one
  exception. `rl-plan` and `rl-ci-agent-plan` share `parts/agent-read.json.tftpl` inside their inline
  policies.
- **No resource type** (service authorization reference, read 2026-12-16): `ListAgentRuntimeVersions`
  and `ListAgentRuntimeEndpoints`, like `ListAgentRuntimes`, take `"*"` with the region condition. The
  `"*"` list of `roles.tftest.hcl` grows from nine to sixteen actions (these three, `CreateAgentRuntime`
  and the three X-Ray actions of `rl-agent`).
- **The operator's runtime ARN ends in ten `?`** (`runtime/rl_agent-??????????`): IAM's `*` also matches
  `/`, so `runtime/rl_agent-*` would cover `…/runtime-endpoint/DEFAULT` and T7 would not hold. The
  part `rl-operator-agent` has its own golden file under `tests/golden/parts/` until the takeover (D8).
- **CI denies without a wildcard**: `NotAction` lists the IAM reads by name, on `role/rl/ci/*`, the
  managed policy, the OIDC provider and the Brief 6 state keys. The CI plan role lists the bucket only
  under `project47/infra-agent/*` (Brief 5b, U8).
- Alarm names follow the runtime (`alarm:rl_agent-*`). `CreateAgentRuntime` also lists
  `iam:PassWorkloadIdentityTemplate` and `PassCapacityProvider` as related actions; neither is granted
  until the first deploy shows a need.
- Access Analyzer's `SPECIFIC_GITHUB_REPO_AND_BRANCH_RECOMMENDED` on the pull request statement of
  `rl-ci-agent-plan` is accepted in `check_golden.py`, as in Brief 5b.
- Security gate, WARN accepted for A0, a gate for the workflow pull request (A9): the pull request
  statement of `rl-ci-agent-plan` cannot pin the workflow file, so any branch of this repository can
  act as that role, write under `project47/plans/` and take the `infra-agent` lock. The `apply` job
  must therefore compare the plan file with the SHA-256 output of the `plan` job of the same run on
  `main` (D5), never with anything read from S3, and the plan key carries that run's ID.

**A1. Dependencies** (decision P1). **A2. Model** (A2). **A3. Output**: structured output with the
version 2 schema from `rl_common`, then the output policy table (A5). **A4. Limits** (A4).

A1 done on 2026-12-16 (branch `a1-dependencies`), with three differences from P1:
- The zip lock comes from its own `agent/requirements-runtime.in` (no `pytest`, no `pyyaml`), not
  from `requirements-agent.in`.
- Both locks use `--exclude-newer 2026-12-13T00:00:00Z`. Without it, the resolver took releases
  from the last three days, among them boto3 1.45.1 of 2026-12-16 and python-dateutil 4.0.0.
  The header of each lock records the command.
- The versions chosen differ from Brief 6's lock in boto3 and botocore (1.44.23, not 1.45.0) and
  fastmcp (4.2.9, not 4.2.10). Unchanged or as planned: strands-agents 1.69.0, bedrock-agentcore
  1.30.0, aws-opentelemetry-distro 0.24.0 (OpenTelemetry 1.45.2), mcp 2.3.0, mcp-proxy-for-aws
  2.0.1, httpx2 2.18.1, pydantic 2.14.4.

The laptop lock has 150 packages and the arm64 lock has 144. The laptop lock installs with
`--require-hashes` into a Python 3.13 `.venv`, and the whole test suite passes there (623 tests).
On this laptop, pytest needs `--basetemp` inside the repository, because its default folder in
`%TEMP%` is not writable.

A2 to A5 done on 2026-12-16 (branch `a2-a5-agent-core`). The new modules are `agent/model.py`,
`agent/limits.py`, `agent/output.py` and `agent/core.py`. The tests are `agent/tests/test_model.py`
and `agent/tests/test_core.py`, with the scripted model in `agent/tests/fake_model.py`. No file that
Brief 6 A7 or B1 changes is touched. The API was checked against the installed Strands 1.69.0.
Differences from the decisions above:
- **A2.** `max_tokens` is 2000, not 800, and top-k is 1 (`additional_request_fields`). Brief 6's
  first live run (2026-12-15) got `ModelErrorException` from Nova Lite with 800 and no top-k
  (`agent/local.py`). The client's read timeout is 60 s, its connect timeout 10 s, and it makes at
  most 2 attempts. `RL_REGION` must be `eu-north-1`. `RL_MODEL_ID` must be one foundation model ID:
  no geo prefix, no ARN.
- **A4.** The guard is a hook provider on `BeforeModelCallEvent`, `BeforeToolCallEvent` and
  `AfterToolCallEvent`. It reads the wall clock from an injectable clock. A `threading.Timer` covers a
  model call that hangs.
- **A5, "never stops".** The text-only model ends with reason `structured_output` after 3 model
  calls, not with `limit_turns`. Strands forces `report_triage` after a turn without a tool call, and
  the 2 attempts run out first.
- **A5, "malformed".** "Malformed" means input outside the tool's JSON schema. Strands turns tool
  input that is not JSON into `{}`, so the schema check catches it, but only for a tool with a
  required field. `run_triage` therefore refuses a tool without one. The gateway tools have them.
- **A5, output model.** `report_triage` is strict Pydantic (`extra="forbid"`, no type conversion).
  Its enums and descriptions come from `rl_common.schema`, and a test compares the tool spec with
  schema 2. `agent.answer.finalize` then checks schema 2 in full, the evidence IDs and policy P1.
- **A5, "schema-valid escalate".** This means the final answer `rl_common.policy.ESCALATE`, as in
  Brief 6. A full schema 2 escalate proposal cannot exist without evidence, because `unknown` needs at
  least one evidence ID.
- **A3, what moves on.**
  - The `recorder` argument of `run_triage` waits for A7, which defines the record.
  - Setting `source` stays with the tools that A6 builds.
  - The new reason codes (`agent.limits.REASONS`) differ from Brief 5's (`evals/metrics.py`, for
    example `budget_stops`). A6 maps them when `agent/local.py` moves to the core.
- **Tests in CI.** `python.yml` runs Python 3.12 with `requirements-ci.txt`, which has neither
  Strands nor Pydantic nor boto3. Like the live client test of Brief 6, the tests that need these
  packages skip there: all of `test_core.py` and two tests of `test_model.py`. They run locally on
  3.13 (668 tests pass) and, from A8 on, in `agent.yml`. A local copy of the CI environment
  (Python 3.12, `requirements-ci.txt` only) gives 638 passed and 4 skipped.
- **A8 (branch `a8-packaging`, 2026-12-16).** `tools/package_agent.py` (`build`, `check`,
  `import-check`), `.github/workflows/package.yml` (reusable, `ubuntu-24.04-arm`) and `agent.yml`
  (tests on 3.13 with no skips, then `package.yml`). Two local builds in WSL were byte-identical
  (52 MB zip, 149 MB unpacked) and passed the content test; `import-check` runs only on arm64 with
  3.13, so in CI. Differences from the plan:
  - The zip needs an entry file, so `agent/runtime_app.py` exists now with `{"mode": "info"}` only;
    A6 adds `triage` and `selfcheck`.
  - `release.yml`, the job `publish` and `tools/release_pr.py` wait for Session B: `publish` needs
    `rl-ci-agent-deploy` through OIDC, which ADR 0007 allows only once accepted.
  - `release.draft.json` holds the git SHA, the zip hash and size, the S3 key `agent/agent.zip`,
    the runtime, the platform, the lock hash and the run ID. The prompt, tool manifest and policy
    hashes and the model ID come with A6, A9 and Session B.
  - uv writes the build machine's interpreter into the scripts in `bin/`; the build replaces that
    line with `#!/usr/bin/env python3`, and those scripts get mode 0755.
  - The lock is `agent/requirements-runtime.lock` (P2 wrote `agent/requirements.lock`).
  - A10: OpenTelemetry calls `uuid4()` at its own import, and `BedrockAgentCoreApp()` stores
    `time.time()` for its ping status. Neither is run data; the test patches AWS clients and UUIDs
    after the libraries are loaded.
- **A6 and A7, first part (branch `a6-a7-entry-points`, 2026-12-17).** Done: the Runtime entry point
  and the shared pieces. Not done: moving `agent/local.py` (the Brief 5 Converse loop, which
  `evals/` and 400 tests still use) onto the Strands core, and `{"mode": "selfcheck"}`.
  - `agent/strands_tools.py` builds the two gateway tools from `gateway/tools.schema.json` through
    `agent.tools.ToolRunner`, so `source` is set by the code. An answer that is neither a result nor an
    expected error stops the run with the new reason `gateway_error`. `core.run_triage` accepts a
    function that takes the guard and returns the tools, for this.
  - `agent/runtime_app.py` answers `{"mode": "triage", "alert": …}`: live gateway
    (`RL_GATEWAY_URL`, pattern `rl-tools-live-…`, checked), the role's own credentials
    (`mcp_client.connect(profile=None)`), `source = "live"`, a response with the record. A bad alert
    is `bad_alert`, a missing variable `config` (checked before the Bedrock client is built), and a
    gateway that cannot be reached ends as `escalate` with `gateway_error` and the exception type only.
  - `agent/prompts/system.md` is the system prompt (moved out of `local.py` unchanged, so every
    replay hash holds); `rl_common/texthash.py` is the one text hash of A9 (CRLF becomes LF).
  - `tools/package_agent.py` ships the new modules, the prompt and `gateway/tools.schema.json`;
    `release.draft.json` gains `prompt_hash` and `tool_manifest_hash`. The manifest hash covers the
    schema file only: `gateway/tests/expected_tools.yaml` of the plan does not exist in this
    repository.
  - `agent/record.py` writes `evidence.json`, `proposal.json` and `meta.json` masked and never over an
    existing folder. `responses/turn<k>.json` waits for Session B, because Strands gives the hooks no
    raw response yet.
  - `agent/tools.py` no longer imports the case corpus at module level, so the Runtime needs no
    `cases/` and no YAML reader from this code.
- **A6, second part (branch `a6-second-part`, 2026-12-18).** Done: `{"mode": "selfcheck"}` (`agent/selfcheck.py`).
  Not done: moving `agent/local.py` onto the Strands core.
  - The six rows are constants of the module; a test keeps them equal to rows 17 to 22 of
    `gateway/tests/decision_matrix.yaml`. The calls are made with the Runtime's own credentials, one
    connection per gateway. The decision comes from the answer (a result or an error body of the
    function is ALLOW, a refusal of the gateway is DENY, a broken connection is `unreachable` and
    fails). The output has the rows, `expected`, `observed`, `passed` and a `summary`; the date and
    the file name are left to the writer, `tools/triage.py --selfcheck`. No evidence text, all strings masked.
  - Rows 17 and 18 call the **cases** gateway, which the Runtime did not know. Owner decision
    (2026-12-18): a new SSM parameter `/rl/agent/cases-gateway-url` in `infra/` and the variable
    `RL_CASES_GATEWAY_URL`, read by `selfcheck` only. The IAM statements of `rl-agent` already allow
    `InvokeGateway` on both gateways. `bootstrap/` adds the parameter's ARN to `rl-apply` and `rl-plan` (as
    the live URL) and to the two agent parts (`rl-ci-agent-plan` reads it, `rl-ci-agent-deploy` reads it
    through `rl-agent-stack`). Order of the owner's applies: `bootstrap`, then `infra`, then the
    release pipeline; `infra-agent` fails its plan until the parameter exists.
  - `tools/policy_matrix.py` now takes `classify` from `agent.selfcheck`, so the two say the same words.

- **A9, first part (branch `a9-agent-runtime-terraform`, 2026-12-17).** Done: the module and the root.
  Not done: the jobs `plan`, `apply` and `publish`, `tools/oidc_env.sh`, `mask.py`,
  `check_workflows.py` (a parallel session brings them over from Brief 5b) and `tools/release_pr.py`.
  - `infra/modules/agent-runtime/`: runtime (T2, T3), endpoint `live` pinned to `live_version` (T5), the
    zip checked by a postcondition on `aws_s3_object` against the base64 SHA-256 that
    `release.draft.json` now carries as `zip_sha256_base64` (T4), log group, three metric filters and
    the alarm (O3). `platform_version` has no default.
  - `infra-agent/`: the root (state `project47/infra-agent/terraform.tfstate`), reads
    `agent/release.json` and the SSM parameter `/rl/agent/gateway-url`, which the live gateway of
    Session B (B3) must write. `agent.auto.tfvars` holds `live_version = "1"` and, since 2026-12-17, `platform_version = "V1"`
    (the owner's choice); `.gitignore` and CLAUDE.md allow that one file.
  - `terraform.yml` check now also runs the module's tests and `infra-agent`.
  - Session B, B1 (2026-12-17): the jobs `plan` and `apply` in `terraform.yml`, `release.yml` with `package`,
    `publish` and `release-json`, and `tools/{ci_aws,plan_store,publish_zip,release_json,release_pr}.py`
    with tests. The draft of `release.json` now carries `model_id` and `policy_hash`; `version` is
    `YYYY.MM.DD-<run number>`. Known: the saved plan stays in S3 after a failed apply (no lifecycle rule
    for `project47/plans/` yet), and the first plan on the pull request fails on the missing
    `agent/release.json`, which is expected until the first release pull request.
  - Owner tools for B2, B3, B5 and B7, written before the runtime exists and tested with a fake AWS
    session only (not yet run against AWS): `tools/triage.py` (`--alert`, `--info`, `--selfcheck`),
    `stop_sessions.py`, `agent_switch.py`, `rollback_test.py`, `killswitch_test.py`, with the shared
    `tools/agentcore_client.py` (runtime ARN built from the profile's account and `RL_RUNTIME_ID`, one
    session per call, ledger `results/agent/sessions.jsonl`). `--selfcheck` only saves what the runtime
    answers: the `selfcheck` mode itself is the second part of A6. The kill switch test and the rollback
    test write `results/killswitch/` and `results/rollback/`.
  - Differences from the plan: the module's failure tests sit in `infra/modules/agent-runtime/tests/`
    (a root cannot expect a failure inside a module); `release.json` needs `version`, `s3_key`,
    `s3_version_id`, `zip_sha256_base64`, `prompt_hash` and `model_id`.
- **For O2 (telemetry).** When tool input is not JSON, Strands logs up to 200 characters of it at
  WARNING (logger `strands.event_loop.streaming`). That is model output. `agent/telemetry.py` withholds
  the text, and the canary test covers it.

O1 to O3 written on 2026-12-22 (`agent/telemetry.py`, branch `agent-telemetry`). The canary test
`agent/tests/test_telemetry.py` starts the agent in a process of its own through the real
auto-instrumentation, with the filter and, as the control, without it. Differences from the decisions:
- **O1.** The finished spans are exported before the answer goes back, because the caller then stops the
  session. The server span `POST /invocations` ends after the answer, so it is usually lost.
- **O2, more than attributes.** Events, links and status texts are dropped. A span or tool name the code
  does not know becomes `other`, because a model can ask for a tool that does not exist. OpenTelemetry logs
  and metrics are not exported. A Python log message passes only if its logger and its template are on a
  list; any other one leaves its file and line, and an exception its type.
- **O2, the SDK.** Nothing public replaces the span processors, so the filter reaches into the SDK. If a
  library update moves them, the agent does not start, and the test shows it before a release.
- **O3.** `limit` is the reason code of whatever stopped the run before its answer was checked, for example
  `gateway_error`, not only of a numeric limit. `tool_errors` counts the tool answers with an error, plus
  one for a gateway that gave no usable answer.

**A5. Tests with a fake model, no AWS.** A scripted model provider with these cases; each test
asserts the reason code, a schema-valid `escalate` and that no model or tool call follows the limit:

| Fake model | Limit that must fire |
|---|---|
| always calls a tool (different arguments) | tool-call cap 8, or model turns 6, whichever the script hits first; one test for each |
| calls the same tool with the same arguments | loop detector on the third call |
| returns a malformed tool call | one repair, then `malformed_tool_call` |
| never stops (text, no final answer) | model turns 6 |
| reports huge token usage | total tokens |
| slow (injected clock) | wall clock 90 s |
| tool answers `agent disabled` | `agent_disabled` |

**A6. Entry points** (A3, A8). Brief 6 A7 leaves `agent/local.py` as the Converse loop of Brief 5
with the gateway tools; Brief 7 replaces that loop with the Strands core and keeps its interface
(`--case`, profile `rl-triage`, cases gateway), so the Brief 6 acceptance check still passes. **A7. Recording** (A7): a test feeds a response with an access key
pattern and the canary string and finds neither in the written files.

**A8. Packaging and release pipeline** (P2 to P4): `tools/package_agent.py`, the zip content test
(entry file at the root, prompt files, the five packages, modes 644 and 755, no `__pycache__`, no
Windows path separators), `release.draft.json`, `package.yml`, `release.yml`,
`tools/release_pr.py`.

**A9. Terraform module and deploy pipeline, written and tested, not applied** (T1 to T6).
`terraform test` with a mocked provider: runtime name, `PYTHON_3_13`, no authorizer block, both
lifecycle numbers, the environment variables, `live` pinned to `var.live_version`. The `plan` and
`apply` jobs of `terraform.yml` with `tools/oidc_env.sh`, the plan file in S3 and the hash check
(D5); `tools/check_workflows.py` learns the two roles. `tools/mask.py` with a unit test: a plan text
with a fake account ID, a gateway suffix and a request ID comes out masked.

**Checkpoint A:** `agent.yml` is green and references no secret; the artifact `agent-zip` exists
and its hash is the same in two builds; `terraform validate` and `terraform test` pass; a local
`terraform plan -lock=false` of `infra-agent/` as `rl-plan` shows the runtime, the endpoint and the
log group and nothing else; the jobs that assume a role wait on a branch and pass
`check_workflows.py`.
If the cases gateway exists: one `python -m agent.local --alert disk-full` returns a valid version
2 proposal.

### Session B — Runtime (about 5 hours)

**B0. Owner:** section 4, "Before Session B".

**B1. First pipeline run and first apply** (steps 9 and 10). First the pull request with the jobs
that assume a role (A9). On it, `rl-ci-agent-plan` posts a masked plan comment, the run log shows
`***` wherever the account ID would be, and `oidc_env.sh` shows token claims that match the trust
(claim names and trust-relevant values only). Then the release pull request (`release.json` of the
first publish) with `live_version = "1"`: the plan shows the runtime, the endpoint `live` and the
log group, nothing else → merge → owner approves → apply. If `CreateAgentRuntime` is denied (Free
plan, SCP, missing action), stop and report the exact error; every `AccessDenied` in the apply log
becomes one added action in `bootstrap/`, applied locally, nothing broader. Then
`tools/triage.py --info`: the answer carries the release and the prompt hash of `release.json`.
An `--info` call on `DEFAULT` is denied (T7). On V2 the create takes minutes; that is normal.

**B2. Rollback test** (step 11). Change one word in a prompt → code pull request → publish →
release pull request (version 2) → pull request `live_version = "2"` → `--info` shows the new
prompt hash. Then the rollback pull request `live_version = "1"`. `tools/rollback_test.py
--pr <number>` follows the run of the merge commit through the GitHub API, calls `--info` on `live`
every two seconds, each time in a new session that it stops again, and ends at the first answer
with the old prompt hash. It records `merged_at`, `approved_at`, `apply_started_at` (start of the
`terraform apply` step, from the API and from the job summary) and `first_old_version_at`. The
brief's number is `first_old_version_at − apply_started_at`; the README also gives merge to old
version, because that is what an operator waits for. Runner and laptop clocks are both
NTP-synchronised; the record states that the number is accurate to about a second. Record:
`results/rollback/<UTC>.json` and the README.

**B3. Invocation** (step 12). `tools/triage.py --alert <name>` (profile `rl-operator`, endpoint
`live`, session per T8). `tools/drill.py --with-agent` waits for the alert, calls it and records
alert time, proposal time, proposal, evidence IDs, tokens and trace ID. `{"mode": "selfcheck"}`
runs rows 17–22 of the Brief 6 matrix as `rl-agent` (A8) and `tools/triage.py --selfcheck` writes
`results/gateway/matrix-<date>-rl-agent.json` next to the `rl-triage` rows of Brief 6.

**B4. Live runs** (step 13). Node on. Two runs each for `disk-full`, `oom-kill`, `silent-stop`,
one after another, never two faults at once. By the Brief 4 plan `silent-stop` needs about 17 minutes
per run before its alert fires, so plan about 90 minutes of node time. Six directories under `results/agent/`.

**B5. Kill switch test** (step 14). `tools/killswitch_test.py`: starts triage runs back to back,
switches off, and records the time from the switch to the first run whose tools answer
`agent disabled`; then switches on and confirms a normal run. The resolution is one run length plus
the live tool's cache of up to 10 s (K1); the record says so.

**B6. SHOULD.**
- Traces (O1) and the canary (O2): one run on the evidence file with the canary; search spans and Runtime logs, where it must be missing, and the log of the cases gateway, which keeps the message bodies and so shows that the search finds it; confirm model invocation logging is still off.
- Metric filters and the alarm (O3); one forced token-heavy run to see the metric move.
- `runbooks/agent-degraded.md`: detect, switch off (seconds, from the laptop), fall back to the rule script, verify; a rollback through the pipeline comes after the switch, never instead of it, because it needs a pull request and an approval (the measured time from B2 is in the runbook).
- Six more runs, three of them "false page" runs on a healthy system, to reach twelve.
- `docs/adr/0006-strands-on-runtime.md`: code and not the managed harness; Runtime and not Lambda; which platform version and what it costs.

**B7. Close the session.** `tools/stop_sessions.py` → every session in the ledger is stopped; node
off (`rl-autostop` is the safety net, not the plan); `tools/cost_report.py`; README table
"Agent, live" with the footer from the brief; rollback time and kill switch time in the README.

**Checkpoint B:** section 9.

---

## 7. Records

`agent/release.json` (committed; no bucket name):

```json
{
  "version": "2026.12.20-1",
  "git_sha": "…",
  "zip_sha256": "…",
  "s3_key": "agent/agent.zip",
  "s3_version_id": "…",
  "prompt_hash": "…",
  "tool_manifest_hash": "…",
  "policy_hash": "…",
  "model_id": "amazon.nova-lite-v1:0",
  "published_by_run": "…"
}
```

`results/rollback/<UTC>.json`:

```json
{
  "from_version": "2",
  "to_version": "1",
  "pr": 0,
  "run_id": "…",
  "merged_at": "…",
  "approved_at": "…",
  "apply_started_at": "…",
  "first_old_version_at": "…",
  "rollback_seconds": 0,
  "merge_to_old_version_seconds": 0,
  "probe_interval_seconds": 2,
  "clock_note": "runner and laptop NTP-synchronised, about 1 s"
}
```

`results/agent/<run id>/` has `evidence.json`, `proposal.json` and `meta.json` (`agent/record.py`; no evidence
text). `meta.json`:

```json
{
  "mode": "triage",
  "release": "2026.12.20-1",
  "prompt_hash": "…",
  "model_id": "amazon.nova-lite-v1:0",
  "region": "eu-north-1",
  "reason": null,
  "stop_reason": "…",
  "turns": 4,
  "tool_calls": 3,
  "malformed_tool_calls": 0,
  "usage": {"input": 9120, "output": 310, "total": 9430}
}
```

A live run also has `drill.json` (`tools/drill.py`). A run that does not count, because no answer came or the
drill recovered first, has `error.json` instead: the same keys and the reason. Times are ISO 8601 UTC; the
first two are null for `false-page`:

```json
{
  "scenario": "disk-full",
  "alert": "NodeFilesystemAlmostFull",
  "node": "project43",
  "fault_started_at": "…",
  "alert_fired_at": "…",
  "proposal_at": "…",
  "trace_id": "…"
}
```

`results/agent/sessions.jsonl` is the ledger: when each session started and stopped. Its `run_id` is the name
of the folder.

---

## 8. Cost model

Prices: `eu-north-1`, Price List API, publications 2026-11-30 (AgentCore) and 2026-12-11 (Nova Lite).

| Item | Basis | Cost |
|---|---|---|
| Model, one triage | at most 40 000 tokens, almost all input | at most 0.003 USD |
| Runtime, one session | worst case 1 vCPU for 90 s and 1 GB for 390 s (90 s run and the 300 s idle timeout, if the stop call fails), at the V2 rates. Billing is per second on actual use; CPU is not billed while the agent waits for the model or a tool | about 0.005 USD |
| Gateway, one triage | at most 8 tool calls | 0.00004 USD |
| Twelve live runs, the tests, about 40 sessions in all | | under 0.50 USD |
| CloudWatch logs, spans, 3 metric filters, 1 alarm | small volumes, inside the free allowance | about 0 |
| S3, zip versions | a few zips of tens of MB | about 0 |
| GitHub Actions, including the arm64 runner | standard runners on a public repository | 0 |
| EC2 node during live sessions | about 0.12 USD per hour, about 4 hours | about 0.50 USD (listed apart, as the brief says) |

Brief 7 as a whole: about 1 to 2 USD of the credits. What can go wrong: a session left idle bills
memory for at most 15 minutes (`max_lifetime`), so even a forgotten session is cents.

---

## 9. Acceptance checks (from the brief) and how each is proven

| Check | Proof |
|---|---|
| The local run and the Runtime run return the same contract; every output is schema-valid or an escalation | contract test in CI; every `proposal.json` of the live runs validated by `tools/cost_report.py --validate` |
| Six live runs recorded with trace IDs, evidence and model responses | six directories under `results/agent/`, each with `drill.json` (trace ID), `meta.json`, `evidence.json`, `responses/` |
| README table "Agent, live" with the footer | generated from the run records by `tools/cost_report.py` |
| Rollback time and kill switch time in the README | `results/rollback/*.json`, `results/killswitch/*.json` |
| Decision matrix rows for `rl-agent` pass live | rows 17–22 from `selfcheck` (A8), saved next to the Brief 6 matrix results; row 19 may end in `no_target` without a node, which still shows that IAM and Cedar allowed it |
| CI green without AWS credentials: fake-model tests, limit tests, zip content test | `agent.yml` and `package.yml` on `main`: they reference no secret, and their first step fails if any `AWS_*` variable is set. No job of these two workflows has `id-token: write`; only the `plan`, `apply` and `publish` jobs assume a role, and they are not part of this check |
| After the session no Runtime session is running; the cost is recorded | `sessions.jsonl` all stopped; cost section in the README with the date |

---

## 10. Understanding check (owner, aloud, in English, no notes)

Answers are not written here. The table in section 1 and the run records are the material.

1. What happens between "the alert fires" and "the proposal is stored"? Name each hop, its identity and its log.
2. What is the difference between the `DEFAULT` endpoint and your `live` endpoint, and how do you roll back?
3. What does one trace show, and how did you prove that no evidence text is in it?
4. Which limits exist, and which one fired in your runs?
5. Where do the live results differ from the offline results of Brief 5, and why?

---

## 11. Risks and known pitfalls

| # | Risk | Mitigation |
|---|---|---|
| 1 | **Brief 6 is not finished** (A2b to B8 open on 2026-12-15). Without the live gateway, `rl-agent` and the kill switch there is no Session B. | Section 2: finish Brief 6 first; Session A steps that need only `rl_common` may start earlier on a branch. |
| 2 | `reference-agentcore.md` is missing, and AgentCore changes fast. | Owner supplies it; Claude reports differences before code. The facts in this plan were read on 2026-12-14 from the installed provider and the pages under Sources, not from memory. |
| 3 | The Free plan or an SCP denies `CreateAgentRuntime`. | B1 is the smallest apply and stops on the exact error. |
| 4 | The zip holds x86_64 wheels or a source build. | `--only-binary=:all:` with the aarch64 platform; import test on the arm64 runner. |
| 5 | The entry point names `opentelemetry-instrument` but the distribution is not in the zip. | Zip content test checks the launcher and the package. |
| 6 | `InvokeAgentRuntime` is checked on the runtime ARN and on the endpoint ARN. | T7, simulator table in A0, live test in B1. |
| 7 | The artifact is read by version ID, so `s3:GetObject` alone is not enough. | `s3:GetObjectVersion` for the caller and for `rl-agent` in A0. |
| 8 | `live` silently follows the newest version. | T5; test asserts the endpoint version equals the variable. |
| 9 | A runtime change (environment, lifecycle) creates a version nobody noticed. | T6; `--info` prints runtime version, release and prompt hash. |
| 10 | An idle session bills memory. | T3 and T8: 300 s idle, 900 s lifetime, stop call in `finally`, ledger. |
| 11 | Every session is its own microVM; in-process caches are lost. | No cache is assumed; the tool list and the kill switch are read in every run. |
| 12 | Nova Lite returns a malformed tool call. | A5: validate, one repair, escalate, count. |
| 13 | Evidence text leaks into spans or logs after a library update. | O2: allow-list and the canary test in CI. |
| 14 | The role may write metrics only to `bedrock-agentcore`. | O3: metric filters on log lines. |
| 15 | The metric filters need the log group, and the service may create it first. | O3: Terraform creates the group. If the apply reports that it already exists, import it once. |
| 16 | `mcp` version ranges of the five packages conflict. | P1: resolver dry run first. |
| 17 | The prompt hash differs between Windows and Linux. | A9. |
| 18 | The node is not running when a drill starts. | The drill checks the node first; `info` and the rollback test need no node. |
| 19 | Six runs read as rates. | README footer of the brief: n = 2 per scenario, observations, not rates. |
| 20 | On V2 something created at import time is shared by every session: a run ID, a timestamp, credentials. | A10 and its test. |
| 21 | The built-in token limit is checked before a turn, not during it. | A4: the overshoot is bounded by `max_tokens` and the evidence truncation; the run record shows the real total. |
| 22 | After a rollback a test still sees the new code, because it reused a session. | T6: a new session for every check. |
| 23 | The service default platform version changed to V2 in December 2026 and the provider documentation still says V1. | T2: the variable has no default, so a plan without it fails. |
| 24 | A workflow change gets a role session for something else (a new workflow on `main`, a changed job, a compromised action). | D1: the trust pins `job_workflow_ref` on `main`, and the environment `prod` for the deploy role; `check_workflows.py` checks the jobs; actions pinned by SHA; the owner reviews every workflow change; the deploy role reaches only `infra-agent/` resources. Response: remove the trust statement with a bootstrap apply, then look for the role session `gha-<run id>-<attempt>` in CloudTrail. |
| 25 | A pull request runs its own workflow file with the plan role. | The plan role reads `infra-agent/` only, writes only its lock and `plans/`, and cannot read the other state keys. A plan file from a pull request is never applied (hash check on `main`, D5). Only the owner and Claude push branches. |
| 26 | Claude approves its own deployment with the owner's `gh` token. | D6 denies the call; CLAUDE.md says it; the approval history in the environment shows who approved. |
| 27 | The account ID leaks through a PR comment, a job summary, an `AccessDenied` message or the plan artifact. | D5: masked secret, one redaction step for API text, encrypted plan artifact. B1 checks the first real run by reading its log and comment. |
| 28 | The release pull request comes from `GITHUB_TOKEN` and no plan runs on it. | P4: `tools/release_pr.py` opens it with the owner's token; Actions may not create pull requests. |
| 29 | Rollback through a pull request and an approval is slow in an incident. | The kill switch is the first response (runbook); the measured rollback time is in the README and the runbook. |
| 30 | Local apply and pipeline apply diverge. | D3: local apply only as break-glass from a clean `main`, followed by a pipeline plan with no change. |
| 31 | OIDC in CI contradicts ADR 0001 of Brief 6 and the inherited security gate, which would then block the workflows. | Phase 0: ADR 0007 and the gate's OIDC rules from Brief 5b land in the first pull request, before any workflow assumes a role. |
| 32 | Two states manage the same role, gateway or document. | D7 for the Brief 6 states, D8 for `rl-operator`; `rl-evidence` has one owner, Brief 3 or Brief 6's stand-in (section 2). |
| 33 | No node (Brief 6 X3): the live tool answers `no_target`, so the six live runs end as escalations. | Session B step 13 needs Briefs 3 and 4 (drills, alerts, `silent-stop`); Brief 1 is done. Without them the runs are recorded as "no node" and the brief's table cannot be filled; the owner decides whether to wait. |
| 34 | The kill switch is read with a cache of up to 10 s in the live tool. | K1: the test records the cache, and the measured time is read against it. |
| 35 | The OIDC provider belongs to `projekt41`; if it is removed or changed, every pipeline here fails. | The data source fails loudly in the first plan. Break-glass (D3) still works. Moving the provider is out of scope, as in Brief 5b. |
| 36 | The node tag of Brief 3 (`Project = project43`) and the target of the live tool (`Project = aws-reliability-lab`) differ. | Step 13: both move to the tag `RlLiveTarget = true` before B4; `selfcheck` then shows `no_target` only while the node is off. |
| 37 | A long-lived key elsewhere in the account reaches around the `rl-*` roles. The admin key of `aws_devops` behind a GitHub secret is one stolen `gh` token away, because the token on this laptop can push a workflow to any of the owner's repositories. | Section 4: `aws_devops` moved to OIDC on 2026-12-16 and its CI users and keys are gone; its admin role remains reachable through its `main`. The security agent's section F lists every IAM user with an active key, and the roles that user can assume, on each run. |

---

## 12. Out of scope (as in the brief)

Approval and execution (Brief 8). Agent memory, multi-agent patterns, vector search, the managed
harness. Also: applying `bootstrap/` or `infra/` from CI, a
dashboard and cold-against-warm start (optional in the brief), an alert that starts the agent
without a human (one ADR paragraph at most).

---

## Sources checked on 2026-12-14

- Account facts: read-only AWS CLI calls as `claude-ro` (`iam list-roles`, `iam list-open-id-connect-providers`, `bedrock-agentcore-control list-agent-runtimes` and `list-gateways`, `xray get-trace-segment-destination`, `bedrock get-model-invocation-logging-configuration`, `ssm describe-parameters`, `logs describe-log-groups`).
- Resource schemas: `terraform providers schema -json` and `terraform validate` with `hashicorp/aws` 6.75.0 (the newest release, 2026-12-03). Provider history: both resources since 6.17.0, `code_configuration` since 6.22.0, `platform_version` since 6.68.0 (https://raw.githubusercontent.com/hashicorp/terraform-provider-aws/main/CHANGELOG.md).
- Prices: AWS Price List API, `ServiceCode=AmazonBedrockAgentCore`, `regionCode=eu-north-1`, publication 2026-11-30; https://aws.amazon.com/bedrock/agentcore/pricing/
- GitHub-hosted arm64 runners: https://docs.github.com/en/actions/reference/runners/github-hosted-runners
- Direct code deployment (zip rules, entry point, `uv` command, limits 250 MB zipped and 750 MB unzipped): https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-get-started-code-deploy.html
- Platform versions V1 and V2: https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-v2-optimize.md and https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/doc-history.md
- Versions and endpoints: https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agent-runtime-versioning.md
- Invocation, session ID length 33 to 256, stopping a session: https://docs.aws.amazon.com/bedrock-agentcore/latest/APIReference/API_InvokeAgentRuntime.md and https://docs.aws.amazon.com/bedrock-agentcore/latest/APIReference/API_StopRuntimeSession.md
- Lifecycle settings (defaults 900 s and 28 800 s, range 60 to 28 800 s): https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-lifecycle-settings.md
- IAM actions, ARN formats, both resources checked on invoke: https://docs.aws.amazon.com/service-authorization/latest/reference/list_amazonbedrockagentcore.md and https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-permissions.md
- Service-linked role: https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/service-linked-roles.md
- Regions: https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agentcore-regions.md
- Observability: https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/observability-configure.md
- Strands run limits, hooks, structured output, Bedrock model defaults, MCP transports: https://strandsagents.com/docs/user-guide/sdk/agents/lifecycle-controls/index.md, https://strandsagents.com/docs/user-guide/sdk/agents/hooks-events/index.md, https://strandsagents.com/docs/user-guide/sdk/agents/structured-output/index.md, https://strandsagents.com/docs/api/python/strands.models.bedrock/index.md, https://strandsagents.com/docs/user-guide/sdk/tools/mcp-transports/index.md
- Package versions and their `mcp` requirements: PyPI metadata of the five packages.
- Brief 6 as built on 2026-12-15: `C:\pokusy\project46\PLAN.md`, `CLAUDE.md`, `.claude/settings.json`, `.claude/agents/public-repo-security.md`, `docs/adr/0001-no-aws-access-from-ci.md`, `bootstrap/roles.tf`, `bootstrap/policies/`; roles in the account read with `iam list-roles`.
- Conventions and earlier decisions: `C:\pokusy\project45\PLAN.md`, `C:\pokusy\project44\PLAN.md`, `C:\pokusy\projekt41\PLAN.md` (Phase 4: public outputs and the account ID), `C:\pokusy\project45b\PLAN.md` (OIDC pattern, sections 1b, 1c, 2 and 5), `C:\pokusy\project43\PLAN.md` (`rl-operator`, SSM documents, node tag), Git logs and pull request lists of all these repositories read on 2026-12-16.
- CI users of aws_devops: `iam get-role` on `github-actions-plan`, `-apply`, `-push` (trust = one IAM user each; `-apply` has `AdministratorAccess`).

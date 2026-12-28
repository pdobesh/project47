# project47 — Live triage agent on AgentCore Runtime

The triage agent runs on Amazon Bedrock AgentCore Runtime under its own role, reads evidence through
the tool gateway of Brief 6 and returns a version 2 proposal. It has hard limits, a kill switch,
traces and a named endpoint `live` that is pinned to one version and can be rolled back. It still
only reads and proposes. The plan and all decisions are in [PLAN.md](PLAN.md). Status: closed on
2026-12-28 by the owner's decision. The six live runs, the rollback time and the kill switch time are
recorded below; both `silent-stop` runs ended in a wrong `no_action`. The rest of the SHOULD part
(step 15) is left out, and the teardown (step 17) is deferred: the runtime and the CI roles still exist.

<!-- cost_report:start (written by tools/cost_report.py, do not edit by hand) -->

## Agent, live

| Run | Scenario | Root cause | As expected | Action | Reason code | Alert to proposal | Turns | Tool calls | Tokens | Release |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| [20261226T211131Z](results/agent/20261226T211131Z-disk-full) | disk-full | disk_full_deleted_open | yes | runbook_step | - | 37 s | 3 | 2 | 8 099 | 2026.12.26-9 |
| [20261227T154104Z](results/agent/20261227T154104Z-oom-kill) | oom-kill | oom_kill | yes | propose_pr | - | 27 s | 4 | 3 | 17 542 | 2026.12.26-9 |
| [20261227T165211Z](results/agent/20261227T165211Z-disk-full) | disk-full | unknown | no (expected disk_full_deleted_open) | escalate | structured_output | 40 s | 4 | 2 (2 malformed) | 15 255 | 2026.12.26-9 |
| [20261227T185917Z](results/agent/20261227T185917Z-oom-kill) | oom-kill | oom_kill | yes | propose_pr | - | 42 s | 4 | 3 | 17 848 | 2026.12.26-9 |
| [20261227T203554Z](results/agent/20261227T203554Z-silent-stop) | silent-stop | none | no (expected backup_stale) | no_action | - | 20 s | 2 | 1 | 5 064 | 2026.12.26-9 |
| [20261228T113847Z](results/agent/20261228T113847Z-silent-stop) | silent-stop | none | no (expected backup_stale) | no_action | - | 48 s | 2 | 1 | 5 185 | 2026.12.26-9 |

n = 2 per scenario, observations, not rates. Model: `amazon.nova-lite-v1:0` in `eu-north-1`.

As expected: is the final root cause the one that the recorded cases with the same alert expect (`cases/*/expected.json`), or `none` on a healthy system? This repository defines no expected cause per scenario. Reason code: why the code, not the model, ended a run as an escalation. Its root cause is then `unknown`, which counts as no.

Not counted, and not in the table: [20261228T104038Z](results/agent/20261228T104038Z-silent-stop) (silent-stop). The agent switch was off (`agent_disabled`), so the agent did not triage. The cost below counts it.

Test calls are left out here, but the cost below counts them: [20261222T165828Z](results/agent/20261222T165828Z-NodeFilesystemAlmostFull), [20261223T140557Z](results/agent/20261223T140557Z-NodeFilesystemAlmostFull), [20261223T141111Z](results/agent/20261223T141111Z-NodeFilesystemAlmostFull).

- Rollback from version 4 to 3: 12 s from the start of the apply to the first answer of the old version, 701 s from the merge ([record](results/rollback/20261226T113641Z.json)).
- Kill switch: 13 s from the confirmed `off` to the end of the first refused run; the resolution is one run plus up to 10 s of cache ([record](results/killswitch/20261224T174801Z.json)).

## Cost of Brief 7

As of 2026-12-28, from the run records and the session ledger, not from the bill. List prices of `eu-north-1`, published 2026-12-11 (model) and 2026-11-30 (AgentCore). Amounts in the table are rounded up.

| Item | Basis | Kind | USD |
| --- | --- | --- | --- |
| Model | 9 runs with 79 627 input and 3 546 output tokens | measured | 0.0061 |
| Model, tokens not recorded | 4 runs, 0.003 USD each | bound | 0.0120 |
| Runtime | 52 sessions from start to stop, 1 vCPU and 1 GB | bound | 0.0193 |
| Gateway | 15 sessions, 8 calls each | bound | 0.0006 |
| Total | without the node | at most | 0.0380 |

The bounds rest on the assumptions of PLAN.md, section 8: at most 0.003 USD for the model and 8 gateway calls in one triage, and at most 1 vCPU for 90 s and 1 GB for 390 s in one session, at the dearer of the two list prices (V2). By the same section CloudWatch, S3 and GitHub Actions cost about 0. Runs of the agent outside the Runtime (local, evaluation) are not counted.

Listed apart, the lab node: about 0.12 USD per hour. The live runs used at least 47 minutes, from fault to proposal: 0.09 USD. The plan estimates about 4 hours: 0.48 USD.

---

<!-- cost_report:end -->

This tree started as a copy of [project46](https://github.com/pdobesh/project46) (Brief 6, tool
gateway with policy) at `6a35da8`. Everything below this line is the README of Brief 6 as it was
then, and it describes what this repository inherits. One update since: the decision matrix now has
the live result of its `rl-agent` rows.

---

## Brief 6 — Tool gateway with policy

The triage agent's read-only evidence tools move behind two Amazon Bedrock AgentCore Gateways and are
served as MCP tools. IAM decides which identity reaches which gateway; a Cedar policy decides which tool
inputs are allowed. Both controls sit outside the model. Region `eu-north-1`, AWS Free plan account.

The plan of Brief 6 is in project46. Status at the copy: `bootstrap/` and `infra/` are applied
and the cases are uploaded (Phases A0 to A3). The cases gateway is deployed: its tool function
(Phase A4) and the module `tool-gateway` with one gateway and one target (Phase A5). The MCP client
lists its tools and calls one as `rl-triage`, and an identity without `InvokeGateway` is refused
(Phase A6). The triage agent reads its evidence and runbooks through the cases gateway and gives a
version 2 proposal (Phase A7). Session B starts with the second permissions pull request: the live
tool, live gateway and agent roles, and Transaction Search (Phase B1, applied by the owner). Phase
B2 adds the kill switch, the `rl-evidence` document stand-in and the live tool function (applied).
Phase B3 adds the policy engine `rl_tools` with four Cedar policies (applied), attaches it to the cases gateway
in `LOG_ONLY`, and creates the live gateway in `ENFORCE`. The plan's status line has the details.

| Path | What |
|---|---|
| `bootstrap/` | Every IAM role of the brief, and the account-wide observability settings (`observability.tf`: Transaction Search, delivery resource policies), applied by the owner as the admin identity |
| `bootstrap/policies/` | One policy template per role, and why each pattern is what it is |
| `bootstrap/tests/` | Mocked-provider tests, the golden file of every role and of every resource policy (`golden/resource-policies/`) |
| `infra/` | The lab's resources, applied by the owner as `rl-apply`: the evidence and artifacts buckets (golden files in `infra/tests/golden/`), both gateways (`gateways.tf`), the policy engine and its policies (`policy_engine.tf`), the kill switch and the `rl-evidence` document (`live.tf`, `documents/`) |
| `infra/modules/tool-gateway/` | One gateway (`AWS_IAM`, MCP), its Lambda target, the function and its log group; used once per gateway |
| `gateway/` | The tool schema (`tools.schema.json`), the tool functions (`functions/cases/`, `functions/live/`, shared code in `functions/common.py`), stand-in alert rules and runbooks, and their tests |
| `gateway/policies/` | The Cedar policy templates, one per tool and gateway, and `render.py`, which renders them as Terraform does; golden renders in `gateway/tests/rendered/` |
| `rl_common/` | Shared by the tool functions, the agent and the evaluation: proposal schema 2, redaction, the policy table, evidence IDs, tool error bodies |
| `agent/` | The triage agent on schema 2: Converse loop (`local.py`), the gateway tools with `source` set by code (`tools.py`), answer checks, Bedrock record and replay; the MCP client of the gateways (`mcp_client.py`) |
| `results/gateway/` | Saved gateway checks, masked: the smoke test, the IAM denial, the agent's run on case c001, the live matrix in `LOG_ONLY` and `ENFORCE`, a policy denial with its spans, the identity proof, the kill switch test |
| `requirements-agent.txt` | Hashed dependencies for live runs (MCP client, agent); never installed in CI |
| `evals/` | Evaluation runs, metrics, gates against `evals/baseline.json`, the CI replay step, baseline rules, injection check |
| `cases/`, `casegen/` | 15 synthetic cases and the generator that builds them from `casegen/specs/`; `cases/case_map.yaml` gives each a number and its alert |
| `recordings/v1/`, `results/agent/v1/` | The Brief 5 live run: recordings as recorded, results migrated to schema 2 |
| `tools/` | `apply.py`, `probe_ai.py`, `upload_evidence.py` and `kill_switch.py on`/`off` (owner), `update_golden.py`, `check_golden.py`, `migrate_v2.py`, `build_runbook_map.py`, `package_lambda.py`, `policy_matrix.py` (live matrix), `identity_check.py` (read-only), `killswitch_probe.py` (owner) |
| `docs/adr/` | Architecture decisions |
| `.github/workflows/` | `terraform.yml` and `python.yml`; neither has AWS access |

## Roles so far

| Role | Who assumes it | May do |
|---|---|---|
| `rl-plan` | the owner's read-only user | read what `bootstrap/` and `infra/` manage, read their state |
| `rl-apply` | the owner's admin user | create and change the lab's buckets, Lambda functions, gateways, policy engine, policies, log deliveries, kill switch; `iam:PassRole` on `role/rl/*` to Lambda and AgentCore only |
| `rl-triage` | the owner's read-only user | invoke Nova Lite; invoke the cases gateway, nothing else |
| `rl-tool-cases` | Lambda | read `cases/*` in the evidence bucket |
| `rl-gateway-cases` | AgentCore, for its own gateway only | invoke `rl-tool-cases`, ask the policy engine |
| `rl-tool-live` | Lambda | read the kill switch; send the document `rl-evidence` to instances tagged `RlLiveTarget = true` and read its result; write `live/*` in the evidence bucket |
| `rl-gateway-live` | AgentCore, for its own gateway only | invoke `rl-tool-live`, ask the policy engine |
| `rl-agent` | AgentCore Runtime, for the runtime `rl_agent-*` only (Brief 7) | invoke Nova Lite; invoke both gateways; its own logs, trace segments and metrics in the namespace `bedrock-agentcore` |

## What the decision matrix shows (Brief 6, 2026-12-18)

Both gateways are in `ENFORCE`. `gateway/tests/decision_matrix.yaml` has 23 rows; the column "Decides" names the
layer that decides each one: `iam` (the gateway refuses the caller before any policy runs), `cedar` (the policy
engine) or `function` (the tool function's own input check). Offline, pytest checks every row against the golden
Cedar renders and the function's input check, and CI fails if one differs. Live, `tools/policy_matrix.py` ran the
15 rows of `rl-triage` against both gateways: **15 of 15 as expected**, in `LOG_ONLY` on 2026-12-17 and in
`ENFORCE` on 2026-12-18 (`results/gateway/matrix-2026-12-18-enforce.json`; one denied call with its spans is
`policy-denial-2026-12-18-enforce.json`).

| # | Caller | Gateway | Tool | Input | Expected | Decides | Live, `ENFORCE` |
|---|---|---|---|---|---|---|---|
| 1 | `rl-triage` | cases | `get_evidence` | source `case:c001`, profile `node_disk` | allow | cedar | passed |
| 2 | `rl-triage` | cases | `get_evidence` | source `case:c001`, profile `node_kernel` | allow | cedar | passed |
| 3 | `rl-triage` | cases | `get_evidence` | source `case:c001`, profile `k8s_workload` | allow | cedar | passed |
| 4 | `rl-triage` | cases | `get_evidence` | source `case:c001`, profile `k8s_release` | allow | cedar | passed |
| 5 | `rl-triage` | cases | `get_evidence` | source `case:c001`, profile `backup_status` | allow | cedar | passed |
| 6 | `rl-triage` | cases | `get_runbook` | source `case:c001`, alert `NodeFilesystemAlmostFull` | allow | cedar | passed |
| 7 | `rl-triage` | cases | `get_evidence` | source `live`, profile `node_disk` | deny | cedar | passed |
| 8 | `rl-triage` | cases | `get_evidence` | profile `node_disk` | deny | cedar | passed |
| 9 | `rl-triage` | cases | `get_evidence` | source `c001`, profile `node_disk` | deny | cedar | passed |
| 10 | `rl-triage` | cases | `get_evidence` | source `case:c001`, profile `shell` | deny | cedar | passed |
| 11 | `rl-triage` | cases | `get_evidence` | source `case:c../live/x`, profile `node_disk` | function answers `bad_source` | function | passed |
| 12 | `rl-triage` | cases | `get_evidence` | source `case:c001`, profile `node_disk`, pod `a;rm -rf /` | function answers `bad_pod` | function | passed |
| 13 | `rl-triage` | live | `get_evidence` | source `live`, profile `node_disk` | deny | iam | passed |
| 14 | `rl-triage` | live | `get_runbook` | source `live`, alert `NodeFilesystemAlmostFull` | deny | iam | passed |
| 15 | `claude-ro` | cases | `get_runbook` | source `case:c001`, alert `NodeFilesystemAlmostFull` | deny | iam | not run |
| 16 | `rl-apply` | cases | `get_evidence` | source `case:c001`, profile `node_disk` | deny | cedar | not run |
| 17 | `rl-agent` | cases | `get_evidence` | source `case:c001`, profile `node_disk` | allow | cedar | passed (Brief 7) |
| 18 | `rl-agent` | cases | `get_runbook` | source `case:c001`, alert `NodeFilesystemAlmostFull` | allow | cedar | passed (Brief 7) |
| 19 | `rl-agent` | live | `get_evidence` | source `live`, profile `node_disk` | allow | cedar | passed (Brief 7) |
| 20 | `rl-agent` | live | `get_evidence` | source `case:c001`, profile `node_disk` | deny | cedar | passed (Brief 7) |
| 21 | `rl-agent` | live | `get_evidence` | source `live`, profile `shell` | deny | cedar | passed (Brief 7) |
| 22 | `rl-agent` | live | `get_runbook` | source `live`, alert `NodeFilesystemAlmostFull` | allow | cedar | passed (Brief 7) |
| 23 | `rl-triage` | cases | `get_evidence` | source `case:../live/x`, profile `node_disk` | deny | cedar | passed |

"Not run" means no live call: rows 15 and 16 belong to other identities and are checked offline only. Rows 17
to 22 are `rl-agent`, which had no runtime before Brief 7. They ran inside the Runtime on 2026-12-24, **6 of 6 as
expected** (`results/gateway/matrix-2026-12-24-rl-agent.json`). Row 19 answered `no_target`: there was no lab
node, and the answer still shows that IAM and Cedar allowed the call.

Row 8 (no `source`) is `cedar` because the policy has no permit for it, which is what the offline matrix tests.
Live, the gateway refused the call earlier, on its input schema check, and the engine only logged the DENY; the
outcome is the same in both modes, but the layer that stopped the call was the gateway's schema check.

The matrix shows that the policy does what these rows say. It does not show that the rows are complete.

Other live records of Brief 6:

- **Identity proof** (`tools/identity_check.py`, 2026-12-18): the deployed policies of `rl-agent` and `rl-triage`
  grant none of SSM, Lambda, the Terraform state bucket, IAM, Step Functions or EC2; 16 of 16 checks as
  expected (`results/gateway/identity-2026-12-18.json`).
- **Kill switch** (`tools/killswitch_probe.py`, 2026-12-18): switched off, both live tools answered
  `agent disabled`; switched on, the runbook tool answered normally (`results/gateway/killswitch-*.json`). The
  function was called directly, not through the gateway, so IAM and Cedar were not on that path.
- **Not run live in Brief 6:** the live tool's success path (no lab node, stand-in X3) and everything of
  `rl-agent`, whose matrix rows ran in Brief 7 (above).

Tags: every resource that can have tags carries `Project`, `Repo` and `ManagedBy`. Gateway targets and policies
take no tags; that is the one exception (ADR 0005). More: [ADR 0005](docs/adr/0005-tool-gateway-and-policy.md),
[AgentCore coverage](docs/agentcore-coverage.md), [understanding check](docs/understanding-check.md),
[observations](docs/observations.md).

## Checks without AWS (CI and local)

```powershell
cd bootstrap
terraform init -backend=false
terraform test                     # golden files of roles and resource policies, wildcard rules, trust policies
cd ..\infra
terraform init -backend=false
terraform test                     # bucket golden files, TLS and key rules; gateway, target and function settings; kill switch and document; policies against their golden renders
cd ..
python tools/update_golden.py      # after a policy change: rewrite the golden files, then review the diff
python tools/update_golden.py --module infra
python tools/upload_evidence.py --dry-run --all   # the keys an upload would write; no AWS
python tools/build_runbook_map.py  # alert -> runbook map from the stand-in rules
python tools/package_lambda.py cases   # build/lambda/rl-tool-cases.zip, reproducible; prints its hash
python tools/package_lambda.py live    # build/lambda/rl-tool-live.zip
python -m gateway.policies.render --check   # the golden Cedar renders match the templates (--write rewrites them)
python -m casegen.build --check    # the cases match their specs
python -m pytest                   # the folders in pytest.ini
python -m evals.ci                 # replay the latest recordings and gate them (archive only until the first run through the gateway)
python tools/migrate_v2.py --check # nothing left on proposal schema 1
```

## Stand-ins

Briefs 1 to 4 were not done, so some inputs of this brief are stand-ins (PLAN.md, decisions X1 to
X3). Each is replaced by swapping files, not code.

| Stand-in | Replaced by | Where |
|---|---|---|
| Alert rules with `runbook_url` | the alert rules of Briefs 3 and 4 | `gateway/alert_rules.sample.yaml`; `tools/build_runbook_map.py --rules` |
| Four runbooks | the runbooks of Briefs 3 and 4 | `gateway/runbooks/`; `--runbooks` and `--base-url` |
| Recorded evidence | the evidence of Briefs 3 and 4 | `cases/` (synthetic, ADR 0002), uploaded as `cases/<cNNN>/` |
| SSM document `rl-evidence` (X1) | the document of Brief 3 | `infra/documents/rl-evidence.yaml`: the five profiles, read-only commands |
| A lab node tagged `RlLiveTarget = true` (X3) | the nodes of Briefs 3 and 4 | none yet: the live tool answers `no_target`. Its success path is tested with a stubbed SSM only and has **not been run live**. |

## Checks with the read-only profile (local)

```powershell
python tools/check_golden.py       # Access Analyzer validation + IAM policy simulator on the golden files
python tools/kill_switch.py status --profile default   # the live tool's kill switch (from Phase B2 on)
```

## Calls to the cases gateway (local)

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install --require-hashes -r requirements-agent.txt
cd infra; terraform output -json cases_gateway; cd ..   # as rl-plan; gateway_url is never committed
$env:RL_CASES_GATEWAY_URL = "<gateway_url>"
.venv\Scripts\python.exe -m agent.mcp_client --smoke --save                           # as rl-triage
.venv\Scripts\python.exe -m agent.mcp_client --expect-denied --profile default --save # must be refused
.venv\Scripts\python.exe -m agent.local --case c001 --save                            # the agent, as rl-triage
.venv\Scripts\python.exe -m agent.local --case c001 --replay <recording dir>           # no AWS: local tools
```

## Probe and apply (owner only)

```powershell
python tools/probe_ai.py --profile tf-admin   # Phase A1, before the first apply; account ID masked in the output
# bootstrap/ is not applied from here: see below
python tools/apply.py infra        # as rl-apply (from Phase A3 on); builds the Lambda zips first
python tools/upload_evidence.py --all   # as rl-apply, after the A3 apply
python tools/kill_switch.py off    # as rl-apply: the live tool answers "agent disabled" within 10 seconds
python tools/kill_switch.py on
```

`apply.py` applies only a clean checkout of `origin/main`, refuses a plan that destroys or replaces
anything unless `--allow-destroy` is given, and asks you to type `apply`.

`bootstrap/` is not applied from this repository until Brief 7 is moved to `project48`: it shares its
state with that repository and lacks the roles of Brief 8 (see CLAUDE.md).

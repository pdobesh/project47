# project47 — Live triage agent on AgentCore Runtime

The triage agent runs on Amazon Bedrock AgentCore Runtime under its own role, reads evidence through
the tool gateway of Brief 6 and returns a version 2 proposal. It has hard limits, a kill switch,
traces and a named endpoint `live` that is pinned to one version and can be rolled back. It still
only reads and proposes. The plan and all decisions are in [PLAN.md](PLAN.md). Status: Session A
(the agent as code, no apply) has started.

This tree started as a copy of [project46](https://github.com/pdobesh/project46) (Brief 6, tool
gateway with policy) at `6a35da8`. Everything below this line is the README of Brief 6 as it was
then, and it describes what this repository inherits.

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
| `results/gateway/` | Saved gateway checks, masked: the smoke test, the IAM denial, the agent's run on case c001 |
| `requirements-agent.txt` | Hashed dependencies for live runs (MCP client, agent); never installed in CI |
| `evals/` | Evaluation runs, metrics, gates against `evals/baseline.json`, the CI replay step, baseline rules, injection check |
| `cases/`, `casegen/` | 15 synthetic cases and the generator that builds them from `casegen/specs/`; `cases/case_map.yaml` gives each a number and its alert |
| `recordings/v1/`, `results/agent/v1/` | The Brief 5 live run: recordings as recorded, results migrated to schema 2 |
| `tools/` | `apply.py`, `probe_ai.py`, `upload_evidence.py` and `kill_switch.py on`/`off` (owner), `update_golden.py`, `check_golden.py`, `migrate_v2.py`, `build_runbook_map.py`, `package_lambda.py` |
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
| `rl-tool-live` | Lambda | read the kill switch; send the document `rl-evidence` to instances tagged `Project = aws-reliability-lab` and read its result; write `live/*` in the evidence bucket |
| `rl-gateway-live` | AgentCore, for its own gateway only | invoke `rl-tool-live`, ask the policy engine |
| `rl-agent` | AgentCore Runtime, for the runtime `rl_agent-*` only (Brief 7) | invoke Nova Lite; invoke both gateways; its own logs, trace segments and metrics in the namespace `bedrock-agentcore` |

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
| A lab node tagged `Project = aws-reliability-lab` (X3) | the node of Briefs 1 to 3 | none: the live tool answers `no_target`. Its success path is tested with a stubbed SSM only and has **not been run live**. |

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
python tools/apply.py bootstrap    # as tf-admin; prints the ~/.aws/config blocks afterwards
python tools/apply.py infra        # as rl-apply (from Phase A3 on); builds the Lambda zips first
python tools/upload_evidence.py --all   # as rl-apply, after the A3 apply
python tools/kill_switch.py off    # as rl-apply: the live tool answers "agent disabled" within 10 seconds
python tools/kill_switch.py on
```

`apply.py` applies only a clean checkout of `origin/main`, refuses a plan that destroys or replaces
anything unless `--allow-destroy` is given, and asks you to type `apply`.

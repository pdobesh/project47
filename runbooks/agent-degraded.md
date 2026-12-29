# The live triage agent misbehaves

For the owner of the lab. The agent only reads and proposes, so nothing on a node depends on it: when in
doubt, switch it off first (step 1) and look for the cause afterwards.

Run every command in WSL bash, from the root of the checkout that you use for live runs. Its `.venv` is needed, and
its file `results/agent/sessions.jsonl` knows the sessions to stop. The tools choose their own AWS profile
(`rl-operator`). The runtime ID below is from 2026-12-21; a new runtime has a new one. Read it with the read-only
profile. The folder must have been initialised once: make `infra-agent/backend.hcl` from `backend.hcl.example` and run
the command below with `init -backend-config=backend.hcl` in place of `output -raw runtime_id`.

```bash
WSLENV=AWS_PROFILE AWS_PROFILE=default terraform.exe -chdir=infra-agent output -raw runtime_id
```

## 1. Switch off

```bash
.venv/Scripts/python.exe tools/agent_switch.py off
```

It must print `/rl/agent/enabled = false` and `the live tool is off`. The tool sees the change within 10 seconds.
Measured once, on 2026-12-24 (`results/killswitch/20261224T174801Z.json`): the first refused run ended **13 s** after
`off` was confirmed (14 s after the command started). Expect up to one run length plus the 10 seconds.

If it fails, write the same switch with the other role that may (`rl-apply`), or set the parameter
`/rl/agent/enabled` to `false` in the AWS console (Systems Manager, Parameter Store, `eu-north-1`):

```bash
.venv/Scripts/python.exe tools/kill_switch.py off
```

| The switch stops | The switch does not stop |
|---|---|
| Every new call of the live tools `get_evidence` and `get_runbook`: no new command goes to a node | New runs. Each one still starts and pays for the model until its first tool call |
| Every run that calls a tool: it ends as `escalate` with the reason `agent_disabled` | A run that needs no more tools (it can still return a proposal), and a tool call already in progress |
| | The gateways, the recorded cases (`rl-triage`), and Brief 8's own tool on the same gateway, which `project48` runs |

**If something leaks:** for **evidence** the switch helps: no new evidence is read (a tool call already in progress
still ends). For the **prompt** it does not help at once: new runs still start and send the prompt to the model before
their first tool call. So also stop every caller (step 2), make no run with `--alert` (step 3), and roll back the release
that leaks (step 6).

## 2. Stop what is running

Only the owner's tools call the agent; nothing starts it by itself. Press Ctrl+C in every window that runs `triage.py`
or `drill.py`. This can take 3 minutes. Leave a `drill.py` window open until the drill has recovered.
If `killswitch_test.py` is running, stop it too, then repeat step 1: **it switches the agent on when it ends.**

Then, or from a second window without waiting:

```bash
.venv/Scripts/python.exe tools/stop_sessions.py --runtime-id rl_agent-JwXDrG2BM9
```

It must end with `0 still open` or say `no open session in the ledger`. A session that is not in this checkout's file
ends by itself: after 5 minutes idle, 15 minutes at most.

## 3. Check that it is off

Wait 10 seconds, then make one run. It costs a few model tokens. **If the prompt leaks, do not:** the run sends the
prompt again. Use `--selfcheck` as described below, which needs no model.

```bash
.venv/Scripts/python.exe tools/triage.py --alert NodeFilesystemAlmostFull --runtime-id rl_agent-JwXDrG2BM9
```

The output must contain `"reason": "agent_disabled"`. With `"tool_calls": 0` the run proves nothing: repeat it.
If the model itself fails (`model_error`), use `--selfcheck` in place of `--alert <name>`. It needs no model; in the
file it writes to `results/gateway/`, rows 19 and 22 must say `error:agent disabled`.

## 4. Find the cause

**No one is notified:** the alarm `rl_agent-tokens-5m` has no action. Look at it, and at the line that each run logs:

```bash
aws.exe cloudwatch describe-alarms --alarm-names rl_agent-tokens-5m --query "MetricAlarms[].[StateValue,StateUpdatedTimestamp]" --output text --profile default --region eu-north-1
```

```bash
aws.exe logs tail /aws/bedrock-agentcore/runtimes/rl_agent-JwXDrG2BM9-live --since 1h --filter-pattern '{ $.tokens_total = * }' --format short --profile default --region eu-north-1
```

The line has `tokens_total`, `tool_errors`, `escalated`, `limit` and `agent_version`. The first three are also metrics in
`RL/Agent`. For runs of this checkout, `results/agent/<run id>/` has more: `reason` in `meta.json`, the error of each tool
call in `evidence.json`.

| Sign | Meaning | Does the switch help? |
|---|---|---|
| Alarm in `ALARM` | More than 200,000 tokens in 5 minutes. A run is capped at about 40,000, so it is many runs, not one | Partly: runs get shorter. Stop the caller (step 2) |
| Wrong or unsafe proposals; evidence text in a log | The agent does harm by running | **Yes**, at once |
| Prompt text in a log | Every run that reaches the model can write it again | **Only in part** (step 1). Stop the caller (step 2) and roll back (step 6) |
| `limit_*`, `loop_detected`, `malformed_tool_call`, `unknown_tool`, `structured_output` | The model does not finish properly. Each run has already stopped itself | Yes, if it repeats. Suspect the last release |
| `schema`, `evidence_id`, `policy`, `low_confidence` (only in `meta.json`; `limit` is `null`) | The checks refused the model's answer | Same |
| `agent_disabled` | The switch is off, or the live tool cannot read it | It is already off. Check `agent_switch.py status` |
| `gateway_error` | The gateway did not connect, or gave an unusable answer | No. Run step 3 with `--selfcheck` to see which calls fail |
| `model_error` | The Bedrock call failed. The run logs 0 tokens, so the alarm misses it | No |
| `tool_errors` above 0 | `no_target`: no node with the tag `RlLiveTarget = true` is running, normal when the nodes are off, or more than one is (the log line of `rl-tool-live` then has `instances` above 1: stop all but one). `timeout`, `unavailable`: Systems Manager or S3 | No |
| Escalates, reason `null` | The model's own decision, often after tool errors | No |
| `AWS error: …`, `{"error": …}` or nothing for 3 minutes | No run, so usually no log line and no metric. `config` means wrong settings of the runtime | No. Try the command of step 6.4 (`--info`), which needs no model and no tool |

## 5. Work without the agent

Take the alert's runbook in `gateway/runbooks/` and follow it by hand. It names the evidence profiles to read:
`node_disk`, `node_kernel`, `k8s_workload`, `k8s_release`, `backup_status`. Find the instance ID of the running node
(a node without the tag `RlLiveTarget = true` is not listed):

```bash
aws.exe ec2 describe-instances --filters Name=tag:RlLiveTarget,Values=true Name=instance-state-name,Values=running --query "Reservations[].Instances[].InstanceId" --output text --profile default --region eu-north-1
```

For each profile, send the read-only document and note the command ID that it prints. It runs for some seconds:

```bash
aws.exe ssm send-command --document-name rl-evidence --instance-ids <instance ID> --parameters profile=node_disk --query Command.CommandId --output text --profile tf-admin --region eu-north-1
```

Save the text **outside the repository**, because it is not redacted:

```bash
aws.exe ssm get-command-invocation --command-id <command ID> --instance-id <instance ID> --query StandardOutputContent --output text --profile tf-admin --region eu-north-1 > /mnt/c/<folder>/node_disk.txt
```

The rule script gives a second opinion. It needs all five files `<profile>.txt` in the folder (an unread one may be empty)
and the full Windows path:

```bash
.venv/Scripts/python.exe -m evals.baseline_rules --case C:/<folder>
```

It was written for the recorded cases. On a real node trust it only for `disk_full_deleted_open` and `oom_kill`. It does
not recognise a failed release or a stale backup there, so **`none` does not mean healthy**.

## 6. Roll back, if a release caused it

Only after step 1: a rollback needs a pull request and your approval.

Measured once, on 2026-12-26, from version 4 to 3 (`results/rollback/20261226T113641Z.json`): **701 s** from the merge to
the old version answering, of which 672 s passed before the `apply` job started (mostly the wait for the approval);
**12 s** from the start of `terraform apply` to the old version.

1. Choose the version. **Never 1 or 2:** version 1 cannot use the gateway, version 2 writes prompts and evidence to the
   logs. The oldest version to go back to is 3 (release `2026.12.23-6`, prompt hash `fa204a1d…`). If `live` serves
   version 3, there is no older good version: leave the agent off and release a fix.
2. Open a pull request that changes only `live_version` in `infra-agent/agent.auto.tfvars`. Its plan comment must show a
   change of the endpoint `live` and nothing else.
3. Merge it with rebase, then approve the `apply` job of `terraform.yml` in the environment `prod`.
4. Check the version. `release` and `prompt_hash` must be those of the old release (Git history of `agent/release.json`):

```bash
.venv/Scripts/python.exe tools/triage.py --info --runtime-id rl_agent-JwXDrG2BM9
```

`rollback_test.py` only measures a rollback; it does not make one. A rollback or an apply does not switch the agent on.

## 7. Switch on again

When the cause is known and fixed:

```bash
.venv/Scripts/python.exe tools/agent_switch.py on
```

It must print `the live tool is on`. Wait 10 seconds and repeat the run of step 3. The reason must be `null`. Without a
running node, `escalate` with `no_target` is the right result; only a run with a node shows that evidence arrives.
Before you commit any records of the incident, run the security gate (`CLAUDE.md`).

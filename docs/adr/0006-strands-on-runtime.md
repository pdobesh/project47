# ADR 0006: The triage agent is our own Strands code on AgentCore Runtime

Date: 2026-12-22. Status: records choices already in use. Brief 7 sets the first two; the owner chose
the platform version on 2026-12-17.

## Context

The triage agent of Brief 5 ran on a laptop. Brief 7 puts it live: one call per alert, at most 90
seconds, two read-only tools behind the gateway of Brief 6, one small model (Nova Lite). Three
questions had to be answered: who writes the agent loop, where it runs, and on which platform version.

## Decision

1. **Our own code with Strands Agents, not the managed harness.** The safety of this agent is in the
   code around the model: the code sets `source`, the limits end a run as `escalate`, a wrong answer is
   never repaired, and only an allow-list leaves as telemetry. All of it is tested in CI with a fake
   model and no AWS account. In a managed harness these rules would be settings of a service that CI
   cannot run. The same core also runs on the laptop, so both paths return the same contract.
2. **AgentCore Runtime, not a Lambda function.** A Lambda function would do for this load: the run is
   short and the zip (52 MB, 149 MB unpacked) fits its limits. Runtime was chosen for three things:
   - every session gets its own microVM and every run is one session, so nothing of one run can reach
     the next;
   - versions are immutable and the endpoint `live` is pinned to one of them, so a rollback changes one
     number and touches one resource;
   - CPU is not billed while the agent waits for the model or a tool, and that is most of a run.
   It is also what this brief is meant to teach.
3. **Platform version `V1`, always written out.** `V1` is ready in seconds. On `V2`, creates and updates
   take minutes, and every session starts from one snapshot, so whatever exists before it is shared.
   The code is already safe for `V2` (nothing per run is created at import time, PLAN.md A10). The
   Terraform variable has no default, because the default of the service changed in December 2026.

## What it costs

Prices of `eu-north-1`, Price List API, publication 2026-11-30. The price list names the second pair as the
rates of `V2`; the first pair is taken to be `V1`, which the pricing page does not say. The last column is
the upper bound of one session: 1 vCPU for 90 seconds, and 1 GB for 390 seconds if the stop call fails and
the session idles out.

| Platform version | vCPU-hour | GB-hour | One session, at most |
|---|---|---|---|
| `V1` | 0.0895 USD | 0.00945 USD | 0.0033 USD |
| `V2` | 0.1276 USD | 0.0169 USD | 0.0050 USD |

The model adds at most 0.003 USD per run (40 000 tokens), the gateway next to nothing.

## Consequences

- We maintain the loop, the packaging for arm64 and the telemetry filter ourselves. Every update of
  Strands or of the AWS distribution of OpenTelemetry can change what leaves the process, so CI runs the
  canary test on every change of the agent or its lock files.
- A new zip is a new runtime version. It serves nobody until a pull request moves `live_version`.
- Moving to `V2` is one line in `infra-agent/agent.auto.tfvars` and creates a new version. The way back is
  the same as for any other version.
- A session bills memory until it is stopped or idles out, so every tool that starts one also stops it.

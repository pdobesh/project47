# KubePodOOMKilled

Stand-in runbook (decision X2 in PLAN.md). The runbooks of Briefs 3 and 4 replace it.

The alert fires when a container restarted in the last 15 minutes and its last termination reason is
OOMKilled.

## What to check

1. `node_kernel`: memory cgroup OOM kills, the process that was killed and the cgroup limit.
2. `k8s_workload`: the container's Last State, exit code 137, the restart count, its memory limit and
   the settings that size its memory use (heap size, batch size).
3. `k8s_release`: whether a recent commit changed the limit or those settings.

## What to do

- The container needs more memory than its limit: `propose_pr` that raises the limit or lowers the
  setting that drives memory use, in the GitOps repository. There is no runbook step for this.
- The kills come from the node, not from the container's own limit: `escalate`.
- No OOM kill in the evidence: nothing is wrong, `no_action`.

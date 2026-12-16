# KubeDeploymentRolloutStuck

Stand-in runbook (decision X2 in PLAN.md). The runbooks of Briefs 3 and 4 replace it.

The alert fires when a Deployment has reported Progressing = False for 10 minutes.

## What to check

1. `k8s_release`: the newest ReplicaSet and how many of its pods are ready, the Flux kustomization
   status, the recent commits to the GitOps repository and the diff of the latest one.
2. `k8s_workload`: why the new pods do not start (CreateContainerConfigError, CrashLoopBackOff) and
   what their events and previous logs say.

## What to do

- The latest commit breaks the configuration the new pods read: `propose_pr` that reverts that commit,
  with its full SHA as `revert_commit`. There is no runbook step for this.
- The new pods fail for a reason no commit explains: `escalate`.
- The newest ReplicaSet is fully ready and Flux reports Ready: nothing is wrong, `no_action`.

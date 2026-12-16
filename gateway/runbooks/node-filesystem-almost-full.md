# NodeFilesystemAlmostFull

Stand-in runbook (decision X2 in PLAN.md). The runbooks of Briefs 3 and 4 replace it.

The alert fires when a filesystem of a node has had less than 15 % free space for 10 minutes.

## What to check

1. `node_disk`: which filesystem is full, and whether `du` finds about as much data as `df` reports
   used. A large gap means space held by files that are deleted but still open; the `lsof +L1`
   section names the processes and the files.
2. `k8s_workload`: DiskPressure on the node, evictions, and the pod that runs the holding process.

## What to do

- Deleted files still held open take the space: runbook step `release_deleted_open_files`. It restarts
  the container that holds them, so the kernel frees the space. Action class `runbook_step`.
- Live files take the space: `escalate`; deleting data needs an owner.
- Usage is back below the threshold and `du` matches `df`: nothing is wrong, `no_action`.

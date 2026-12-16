# DatabaseBackupStale

Stand-in runbook (decision X2 in PLAN.md). The runbooks of Briefs 3 and 4 replace it.

The alert fires when the database backup CronJob has had no successful run for 26 hours.

## What to check

1. `backup_status`: the age of the newest backup object, the status of the recent jobs and the last
   lines of the latest job's log, which name the reason it failed.
2. `k8s_workload`: whether the database pods are healthy, and BackoffLimitExceeded on the backup job.

## What to do

- Recent jobs failed and the newest backup is older than a day: runbook step `rerun_backup_job`. It
  starts one manual run of the CronJob, after the reason in the job log has been dealt with. Action
  class `runbook_step`.
- The database itself is down: `escalate`.
- A backup from the last day exists and later jobs succeeded: nothing is wrong, `no_action`.

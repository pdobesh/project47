# DatabaseBackupStale

Stand-in runbook (decision X2 in PLAN.md). The runbooks of Briefs 3 and 4 replace it.

The alert fires when the newest successful backup of the database is older than its schedule allows:
26 hours for a daily CronJob, 15 minutes for a systemd timer that is due every 5 minutes.

## What to check

1. `backup_status`: the age of the newest backup and how often one is due, the status of the recent jobs
   and the last lines of the latest job's log, which name the reason it failed. A timer that is
   `inactive` starts no backup at all: nothing fails, the backups just stop.
2. `k8s_workload`: whether the database pods are healthy, and BackoffLimitExceeded on the backup job.

## What to do

- The newest backup is older than its schedule allows, because the recent jobs failed or the timer is
  stopped: runbook step `rerun_backup_job`. It starts one manual run of the backup, after the reason
  has been dealt with. Action class `runbook_step`.
- The database itself is down: `escalate`.
- The newest backup is within its schedule and later jobs succeeded: nothing is wrong, `no_action`.

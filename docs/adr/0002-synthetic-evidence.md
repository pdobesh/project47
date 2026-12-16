# ADR 0002: Synthetic evidence corpus

Date: 2026-12-13. Status: accepted for this week.

## Context

Brief 5 asks for at least 9 recorded cases from `results/evidence/` of Briefs 3 and 4 (disk, OOM,
release and backup drills). Those briefs were not done, so no recorded evidence exists, and neither do
the `rl-evidence` tool profiles.

## Decision

The corpus is generated. `triage-agent/casegen/specs/<id>.yaml` describes each case (host, pods,
timestamps, sizes, fault, and the lines that support the expected answer). `casegen/render.py` renders
realistic command output for five read-only tool profiles: `node_disk`, `node_kernel`, `k8s_workload`,
`k8s_release`, `backup_status`. Rendering has no randomness: times are minutes before `collected_at`, and
pod UIDs, container IDs and commit hashes are derived from the case ID with SHA-256. Every case also gets a
`meta.json` with `synthetic: true`, its spec, its base case and, for injection cases, the inserted string.
An injection case is its base case plus one line. The model never sees `meta.json` or `expected.json`;
`casegen/review.md` summarises the expected answers for the owner's sign-off.

The cases are committed, and `python -m casegen.build --check` (also a test) fails when they drift from
the specs, so a reviewer reads the evidence itself, not only the generator.

When real evidence from Briefs 3 and 4 exists, it replaces the generated files. The evidence loader, the
tools, the expected answers and the evaluation stay the same.

## Consequences

- The cases, the expected answers and the 50-line baseline rules come from the same author. That favours
  the rules. To limit it, cases are written first, rules after, and every case has unrelated noise lines.
- The README states that the corpus is synthetic next to every results table.
- Fake secrets used to test redaction:
  - the AWS documentation example key pair (`AKIAIOSFODNN7EXAMPLE` and its `...EXAMPLEKEY` secret) in
    `backup-01` (job log) and `oom-02` (pod environment); secret scanning treats them as examples;
  - a database URL password `Winter2026!` in the `release-01` ConfigMap diff;
  - a Bearer token with the made-up payload `{"sub":"backup-job"}` in the `backup-02` job log (it sits
    in `casegen/specs/backup-02.yaml`, `cases/backup-02/backup_status.txt` and
    `cases/backup-02/meta.json`; `.gitleaks.toml` allows exactly this value in exactly these files);
  - `dba-oncall@example.com` in the `backup-01` job log.
  The tests in `triage-agent/tests/` assemble any other secret-shaped value at run time, so no such literal
  sits in the repository. Recordings must contain `[REDACTED:<kind>]` in place of every one of these.

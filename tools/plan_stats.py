"""Count the resource changes in a Terraform plan (`terraform show -json <plan file>`).

Used by the plan job of terraform.yml (PLAN.md, section 5), after `terraform -chdir=infra-agent plan`:

    terraform -chdir=infra-agent show -json tfplan | python tools/plan_stats.py > stats.json

Counts follow Terraform's own summary: a replacement counts once in `add` and once in `destroy`.
`resources` is the number of resources with any change.

The JSON of `terraform show -json` holds every value of the plan, sensitive ones included. It is read
here and never printed: the output holds only counts, resource types, a cost note and the addresses
of the changed resources with their action (create, update, replace, delete, forget). Terraform does
not allow sensitive values in resource addresses (`for_each` keys).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

NO_CHANGE = {("no-op",), ("read",)}

# Cost of the resource types infra-agent/ manages, at its size (PLAN.md, section 8). A type that is
# not listed makes the note say so instead of guessing.
COST_NOTES = {
    "aws_bedrockagentcore_agent_runtime": "billed per second of session use, nothing while no session runs",
    "aws_bedrockagentcore_agent_runtime_endpoint": "no charge of its own",
    "aws_cloudwatch_log_group": "small volumes, 14 days retention",
    "aws_cloudwatch_log_metric_filter": "no charge of its own",
    "aws_cloudwatch_metric_alarm": "one standard alarm, inside the free allowance",
    "aws_s3_object": "a few zips of tens of MB",
    "aws_ssm_parameter": "standard parameters have no charge",
}


def count_changes(plan: dict) -> dict[str, int]:
    counts = {"add": 0, "change": 0, "destroy": 0, "forget": 0, "resources": 0}
    for rc in plan.get("resource_changes") or []:
        actions = tuple(rc.get("change", {}).get("actions") or ())
        if not actions or actions in NO_CHANGE:
            continue
        counts["resources"] += 1
        if "create" in actions:
            counts["add"] += 1
        if "delete" in actions:
            counts["destroy"] += 1
        if "update" in actions:
            counts["change"] += 1
        if "forget" in actions:
            counts["forget"] += 1
    return counts


def action_name(actions: tuple[str, ...]) -> str:
    if "create" in actions and "delete" in actions:
        return "replace"
    if "forget" in actions:
        return "forget"
    return actions[0] if len(actions) == 1 else "+".join(actions)


def changed_resources(plan: dict) -> list[dict[str, str]]:
    """Address and action of every resource with a change, in plan order."""
    changes = []
    for rc in plan.get("resource_changes") or []:
        actions = tuple(rc.get("change", {}).get("actions") or ())
        if not actions or actions in NO_CHANGE:
            continue
        changes.append({"action": action_name(actions), "address": str(rc.get("address", "?"))})
    return changes


def summary(counts: dict[str, int]) -> str:
    text = f"{counts['add']} to add, {counts['change']} to change, {counts['destroy']} to destroy"
    if counts.get("forget"):
        text += f", {counts['forget']} to forget"
    return text


def managed_types(plan: dict) -> dict[str, int]:
    """Resource types that exist after the plan is applied, with their counts."""
    types: dict[str, int] = {}
    for rc in plan.get("resource_changes") or []:
        actions = tuple(rc.get("change", {}).get("actions") or ())
        if rc.get("mode", "managed") != "managed" or actions in {("delete",), ("forget",)}:
            continue
        types[rc.get("type", "?")] = types.get(rc.get("type", "?"), 0) + 1
    return dict(sorted(types.items()))


def cost_note(types: dict[str, int]) -> str:
    unknown = [t for t in types if t not in COST_NOTES]
    if unknown:
        return "not estimated for " + ", ".join(unknown)
    if not types:
        return "nothing to pay for: the root manages no resources"
    parts = [f"{t} x{n}: {COST_NOTES[t]}" for t, n in types.items()]
    return "cost at this size (PLAN.md section 8): (" + "; ".join(parts) + ")"


def load(path: str | Path) -> dict:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def main(argv: list[str]) -> int:
    plan = load(argv[0]) if argv else json.load(sys.stdin)
    counts = count_changes(plan)
    types = managed_types(plan)
    json.dump({"counts": counts, "summary": summary(counts), "types": types, "cost": cost_note(types),
               "changes": changed_resources(plan)}, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

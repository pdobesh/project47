"""The triage agent on one recorded case: the same core as on the Runtime (decision A3).

    python -m agent.local --case c001 [--profile rl-triage] [--tools gateway|local] [--endpoint URL]
                    [--save] [--record DIR]
    python -m agent.local --case c001 --replay DIR [--mode tool|single-shot | --single-shot]
                    [--allow-prompt-drift]

A run goes through agent.core.run_through(), as in agent/runtime_app.py: the same tools, limits, answer
check and reason codes. Only the arguments differ: the cases gateway (endpoint from --endpoint or
RL_CASES_GATEWAY_URL), `source = case:<number>` set by the code (S3), and the identity, which Strands
takes from AWS_PROFILE; main() sets that to --profile. A static access key or a Bedrock API key in the
environment would win over AWS_PROFILE, so main() refuses to run with one. The model and the Region are
the constants of agent.bedrock, which a release takes too. `--tools local` serves the same tool answers
without a gateway.

It prints the answer the Runtime would give, without the model's responses and with the cost. `--save`
writes a masked run log to results/gateway/agent-<number>-<date>.json. `--record` writes the record of
agent/record.py, the responses included, to a new folder DIR.

The case number and name are never sent to the model: they could give the answer away. The alert of the
case (cases/case_map.yaml) is: the model reads it in the task, as an on-call engineer would, and the code
sets it into the proposal (owner decision, 2026-12-16).

The Converse loop of Brief 5 is still here, for the evaluation only: evals/run.py records and replays both
of its modes, CI does so without Strands, and a replay checks the hash of every request, so the
recordings fit this loop and no other. `--replay` runs it on one recorded run, with local tools and no AWS.
- Tool mode: the model calls get_evidence and get_runbook and ends with report_triage. The run ends as
  escalate on an unknown tool name, a wrong gateway answer (`gateway`), an answer without report_triage,
  more than 6 calls, or more than 40 000 tokens.
- Single-shot mode: the code reads all five profiles through the same tools and forces report_triage.
Both end in answer.finalize(), as the core does.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import os
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

from agent import answer, mcp_client, prompts, record, tools
from agent.bedrock import MODEL_ID, REGION, Recorder
from agent.corpus import CASES_DIR, CaseEntry, CaseMapError, case_entry, find_case
from rl_common import schema
from rl_common.evidence import PROFILES

MAX_CALLS = 6
MAX_TOKENS_PER_RUN = 40_000
# Greedy decoding and room for Nova's <thinking> before a tool call, as the Nova tool-use troubleshooting
# guide recommends against ModelErrorException (first live run, 2026-12-15; before: maxTokens 800, no topK).
INFERENCE = {"maxTokens": 2000, "temperature": 0}
ADDITIONAL_FIELDS = {"inferenceConfig": {"topK": 1}}

# botocore prefers these to a profile named by AWS_PROFILE: the key pair signs as whoever it belongs to,
# the Bedrock API key replaces the signature.
OVERRIDES_PROFILE = ("AWS_ACCESS_KEY_ID", "AWS_BEARER_TOKEN_BEDROCK")

SYSTEM_PROMPT = prompts.system_prompt()

TOOL_MODE_TASK = (
    "Alert: {alert}\n\nTriage this alert. Read the evidence you need with get_evidence, each profile at most once, "
    "and the runbook of the alert with get_runbook if it helps. Then call report_triage."
)
SINGLE_SHOT_TASK = "Alert: {alert}\n\nTriage this alert. The evidence of all five profiles follows. Call report_triage."


@dataclass
class Step:
    step: int
    stop_reason: str
    tool_uses: list[str]
    input_tokens: int
    output_tokens: int
    latency_ms: int
    request_sha256: str


@dataclass
class Trace:
    mode: str
    alert: str | None = None
    steps: list[Step] = field(default_factory=list)
    tools_returned: dict[str, str] = field(default_factory=dict)  # "<tool>:<profile or alert>" -> evidence ID
    tool_calls: list[dict] = field(default_factory=list)  # the run log: arguments as sent, endpoint, ID or error
    unknown_tool_requested: list[str] = field(default_factory=list)
    outcome: answer.Outcome | None = None

    @property
    def input_tokens(self) -> int:
        return sum(s.input_tokens for s in self.steps)

    @property
    def output_tokens(self) -> int:
        return sum(s.output_tokens for s in self.steps)

    def as_dict(self) -> dict:
        d = asdict(self)
        d["outcome"] = self.outcome.as_dict() if self.outcome else None
        d["input_tokens"], d["output_tokens"] = self.input_tokens, self.output_tokens
        return d


def _request(messages: list, tool_config: dict, model_id: str) -> dict:
    return {
        "modelId": model_id,
        "system": [{"text": SYSTEM_PROMPT}],
        "messages": messages,
        "inferenceConfig": dict(INFERENCE),
        "additionalModelRequestFields": {"inferenceConfig": dict(ADDITIONAL_FIELDS["inferenceConfig"])},
        "toolConfig": tool_config,
    }


def _call(client, request: dict, trace: Trace, recorder: Recorder | None) -> tuple[dict, list[dict]]:
    call = client.converse(request)
    if recorder:
        recorder.write(call)
    message = call.response.get("output", {}).get("message") or {"role": "assistant", "content": []}
    uses = [block["toolUse"] for block in message.get("content", []) if "toolUse" in block]
    usage = call.response.get("usage", {})
    stop = "model_error" if "error" in call.response else call.response.get("stopReason", "")
    trace.steps.append(
        Step(len(trace.steps) + 1, stop, [u.get("name", "") for u in uses],
             usage.get("inputTokens", 0), usage.get("outputTokens", 0), call.latency_ms, call.request_sha256)
    )
    return message, uses


def _settle(trace: Trace, uses: list[dict], offered: set[str], runner: tools.ToolRunner) -> bool:
    """Set the outcome and return True when this call ends the run. Same order in both modes."""
    total = trace.input_tokens + trace.output_tokens
    unknown = [u.get("name", "") for u in uses if u.get("name") not in offered]
    reports = [u for u in uses if u.get("name") == tools.REPORT]
    if trace.steps[-1].stop_reason == "model_error":
        trace.outcome = answer.escalate("model_error", "Bedrock rejected the model output (ModelErrorException)")
    elif total > MAX_TOKENS_PER_RUN:
        trace.outcome = answer.escalate("token_budget", f"{total} tokens > {MAX_TOKENS_PER_RUN}")
    elif unknown:
        trace.unknown_tool_requested = unknown
        trace.outcome = answer.escalate("unknown_tool", f"requested {unknown}")
    elif reports:
        trace.outcome = answer.finalize(reports[0].get("input"), runner.returned.values(), runner.entry.alert)
    elif not uses:
        trace.outcome = answer.escalate("no_report", f"stopReason {trace.steps[-1].stop_reason} without report_triage")
    return trace.outcome is not None


def _start(mode: str, case_dir: Path, gateway) -> tuple[Trace, tools.ToolRunner]:
    entry = case_entry(case_dir)
    backend = gateway if gateway is not None else tools.LocalGateway(Path(case_dir).parent)
    return Trace(mode, alert=entry.alert), tools.ToolRunner(entry, backend)


def _finish(trace: Trace, runner: tools.ToolRunner) -> Trace:
    trace.tools_returned = dict(runner.returned)
    trace.tool_calls = list(runner.calls)
    return trace


def run_tool_mode(client, case_dir: Path, recorder: Recorder | None = None, model_id: str = MODEL_ID,
                  gateway=None) -> Trace:
    """toolChoice auto. With toolChoice any, Nova Lite re-read the same tools for six calls and never
    reported (Phase 3 checkpoint, 2026-12-15); a text-only turn now ends as no_report instead.
    `gateway`: the backend of the tools (tools.GatewayTools); None serves them locally."""
    trace, runner = _start("tool", case_dir, gateway)
    specs = tools.gateway_specs() + [tools.report_spec()]
    offered = {s["toolSpec"]["name"] for s in specs}
    tool_config = {"tools": specs, "toolChoice": {"auto": {}}}
    messages: list[dict] = [{"role": "user", "content": [{"text": TOOL_MODE_TASK.format(alert=runner.entry.alert)}]}]
    for _ in range(MAX_CALLS):
        message, uses = _call(client, _request(messages, tool_config, model_id), trace, recorder)
        if _settle(trace, uses, offered, runner):
            break
        messages.append(message)
        try:
            results = [
                {"toolResult": {"toolUseId": u["toolUseId"], "content": [{"text": runner.run(u["name"], u.get("input"))}], "status": "success"}}
                for u in uses
            ]
        except tools.GatewayError as exc:
            trace.outcome = answer.escalate("gateway", str(exc))
            break
        messages.append({"role": "user", "content": results})
    else:
        trace.outcome = answer.escalate("step_budget", f"no report_triage after {MAX_CALLS} calls")
    return _finish(trace, runner)


def _sections(runner: tools.ToolRunner) -> str:
    """All five profiles, read by the code through the same tools, for single-shot mode."""
    parts = []
    for profile in PROFILES:
        body = json.loads(runner.run(tools.GET_EVIDENCE, {"profile": profile}))
        if "error" in body:
            parts.append(f'<evidence profile="{profile}" error="{body["error"]}"></evidence>')
            continue
        parts.append(
            f'<evidence profile="{profile}" evidence_id="{body["evidence_id"]}" truncated="{str(body["truncated"]).lower()}">\n'
            f"{body['text']}\n</evidence>"
        )
    return "\n\n".join(parts)


def run_single_shot(client, case_dir: Path, recorder: Recorder | None = None, model_id: str = MODEL_ID,
                    gateway=None) -> Trace:
    """One call with all five evidence texts; toolChoice forces report_triage."""
    trace, runner = _start("single-shot", case_dir, gateway)
    try:
        sections = _sections(runner)
    except tools.GatewayError as exc:
        trace.outcome = answer.escalate("gateway", str(exc))
        return _finish(trace, runner)
    text = f"{SINGLE_SHOT_TASK.format(alert=runner.entry.alert)}\n\n{sections}"
    tool_config = {"tools": [tools.report_spec()], "toolChoice": {"tool": {"name": tools.REPORT}}}
    messages = [{"role": "user", "content": [{"text": text}]}]
    _, uses = _call(client, _request(messages, tool_config, model_id), trace, recorder)
    _settle(trace, uses, {tools.REPORT}, runner)
    return _finish(trace, runner)


MODES = {"tool": run_tool_mode, "single-shot": run_single_shot}


def run_case(entry: CaseEntry, gateway) -> dict:
    """One run of the core on a case, in the shape of the Runtime's triage answer. `gateway`: a context
    manager that gives the backend of the tools."""
    from agent import core, model  # not at module level: the evaluation runs in CI without Strands

    llm = model.build({model.ENV_MODEL_ID: MODEL_ID, model.ENV_REGION: REGION})
    run = core.run_through(gateway, entry, llm, prompts.system_prompt())
    release = {"release": None, "prompt_hash": prompts.prompt_hash(), "model_id": MODEL_ID, "region": REGION}
    return {"mode": "triage", **release, **run}


def run_log(report: dict, number: str, profile: str, day: str) -> dict:
    """The run as it may go into Git: every string masked (account, gateway suffix, request IDs, secrets).
    Token counts are named `usage`: a key with "token" in it and a value after it reads as a credential
    to the redaction rules, and the saved file must be its own masked form."""
    triage = report["triage"]
    proposal = triage["outcome"]["proposal"]
    steps = [
        {"step": step, "stop_reason": response["stopReason"],
         "tool_uses": [block["toolUse"]["name"] for block in response["output"]["message"]["content"] if "toolUse" in block],
         "usage": {name: response["usage"][name] for name in ("input", "output")}, "latency_ms": response["metrics"]["latencyMs"]}
        for step, response in enumerate(report["responses"], 1)
    ]
    return record.masked({
        "check": "agent run through the cases gateway (Phase A7)",
        "date": day, "case": number, "profile": profile, "mode": report["mode"], "alert": report["alert"],
        "tool_calls": report["tool_calls"], "steps": steps,
        "usage": {"input": triage.get("input_tokens", 0), "output": triage.get("output_tokens", 0)},
        "cost_usd": report.get("cost_usd"), "outcome": triage["outcome"],
        "schema_2_problems": schema.problems(proposal) if proposal is not None else None,
    })


def save_run(report: dict, number: str, profile: str, results: Path | None = None, day: str | None = None) -> Path:
    """Write run_log() as results/gateway/agent-<number>-<date>.json and return the path."""
    day = day or dt.date.today().isoformat()
    results = Path(results) if results else mcp_client.RESULTS
    results.mkdir(parents=True, exist_ok=True)
    path = results / f"agent-{number}-{day}.json"
    text = json.dumps(run_log(report, number, profile, day), indent=2, ensure_ascii=False) + "\n"
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _cost(input_tokens: int, output_tokens: int) -> str | None:
    from agent import pricing

    try:
        return str(pricing.cost_usd(pricing.load(), input_tokens, output_tokens))
    except FileNotFoundError:
        return None


def _replay(case_dir: Path, args: argparse.Namespace) -> dict:
    from agent.bedrock import ReplayClient

    trace = MODES[args.mode or "tool"](ReplayClient(args.replay, allow_drift=args.allow_prompt_drift), case_dir)
    return {**trace.as_dict(), "cost_usd": _cost(trace.input_tokens, trace.output_tokens)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the triage agent on one case.")
    parser.add_argument("--case", required=True, help="case number (c001) or case directory under cases/")
    parser.add_argument("--profile", default="rl-triage", help="signs the Bedrock calls and the gateway calls")
    parser.add_argument("--tools", choices=["gateway", "local"], help="default: gateway; a replay always uses local")
    parser.add_argument("--endpoint", default=os.environ.get("RL_CASES_GATEWAY_URL"), help="cases gateway URL (default: $RL_CASES_GATEWAY_URL)")
    parser.add_argument("--save", action="store_true", help="also write the masked run log to results/gateway/")
    parser.add_argument("--record", type=Path, help="also write the masked record of the run to the new folder DIR")
    parser.add_argument("--replay", type=Path, help="replay a run directory of evals.run with the loop that recorded it")
    parser.add_argument("--mode", choices=sorted(MODES), help="only with --replay: the mode of the recording (default: tool)")
    parser.add_argument("--single-shot", action="store_const", dest="mode", const="single-shot", help="same as --mode single-shot")
    parser.add_argument("--allow-prompt-drift", action="store_true", help="only with --replay")
    args = parser.parse_args(argv)
    if args.replay and (args.tools == "gateway" or args.save or args.record):
        parser.error("--replay uses local tools and writes nothing: no --tools gateway, --save or --record")
    if not args.replay and (args.mode or args.allow_prompt_drift):
        parser.error("--mode, --single-shot and --allow-prompt-drift need --replay; evals.run runs both modes live")
    if args.record and (args.record.exists() or not record.RUN_ID.fullmatch(args.record.name)):
        parser.error("--record needs a new folder with a plain name")  # before the run, which costs money
    try:
        case_dir = find_case(args.case, CASES_DIR)
    except CaseMapError as exc:
        parser.error(str(exc))
    if args.replay:
        print(json.dumps(_replay(case_dir, args), indent=2, ensure_ascii=False))
        return 0
    try:
        gateway = contextlib.nullcontext(tools.LocalGateway()) if args.tools == "local" else tools.GatewayTools(args.endpoint, args.profile)
    except ValueError as exc:
        parser.error(str(exc))
    found = [name for name in OVERRIDES_PROFILE if name in os.environ]  # names only, never a value
    if found:
        parser.error(f"unset {' and '.join(found)}: Bedrock would use it instead of --profile")
    os.environ["AWS_PROFILE"] = args.profile  # decision A2: BedrockModel takes no session together with a Region
    entry = case_entry(case_dir)
    report = run_case(entry, gateway)
    triage = report["triage"]
    report["cost_usd"] = _cost(triage.get("input_tokens", 0), triage.get("output_tokens", 0))
    print(json.dumps({key: value for key, value in report.items() if key != "responses"}, indent=2, ensure_ascii=False))
    if args.save:
        path = save_run(report, entry.number, args.profile)
        print(f"saved {path.parent.name}/{path.name}", file=sys.stderr)  # never an absolute path with the user name
    if args.record:
        record.write(report, args.record.parent, args.record.name)
        print(f"recorded in {args.record.name}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())

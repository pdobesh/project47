#!/usr/bin/env python3
"""Search the logs of one recorded triage run for text that must not be there (PLAN.md, decisions O1 to O3).

    python tools/log_check.py 20261223T140557Z-NodeFilesystemAlmostFull

Run it some minutes after the run. It reads only: this repository, CloudWatch and the evidence bucket, with
the profile `default`. The run needs its folder in results/agent/ and its session in the ledger. A run
without a folder, of the kill switch test for example, cannot be checked.

What it looks at, from one minute before the session started to ten minutes after it stopped. The run
line and the metrics are cut at the sessions before and after; the search for text is not, because a
text that must stay inside is a finding whichever session wrote it. Run it at least ten minutes after
the run: before that, logs can still be on their way and the result is "not proven".

    forbidden text   the system prompt, the runbooks, the model's answer and the evidence the run read, in
                     every log group of the region, as written and URL-decoded, each also as
                     agent.mcp_client.mask leaves it. The
                     markers `CANARY-` and `<thinking>` and every --canary TEXT too
    control          a search that finds nothing proves something only if it can find the run. So the session
                     ID or the trace ID of the run must be in the same log. The log of the live gateway has
                     no message body (decision O2), only the trace ID; a body there is a finding
    spans            names and attributes against the allow-list of agent/telemetry.py, no events, no links,
                     and the release and the prompt hash that the run recorded
    run line         exactly one, and data in the three metrics
    model logging    Bedrock model invocation logging is off: it would write prompts to logs or to S3

The log of the cases gateway keeps the message bodies by decision, so a runbook there is no finding.

Limits: a text is searched in windows of 32 characters, 16 apart, so a quote shorter than 47 characters can
be missed. Lines shorter than 24 characters are searched only joined with the short lines next to them, so
one alone between longer lines, or a run of them that stays under 24 characters, is not searched. Base64
and other encodings than JSON escapes and URL encoding are not decoded. What the model wrote between its tool
calls is not recorded, so only its markers can be searched. The prompt is taken from this checkout and
from its Git history; only this checkout's runbooks are searched as runbooks (the ones the run read are
searched as evidence).

The output holds names and counts, never a text from a log, the evidence or the answer, and it goes
through tools/mask.py: it may be pasted into a pull request.

Exit codes: 0 as decided, 1 something is not as decided, 2 not proven: a record, an evidence text, the
run read no evidence, the control or a metric is missing, or AWS answered with an error. With both 1 and 2 it is 1.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from collections.abc import Iterable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import unquote, unquote_plus

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agentcore_client as ac  # noqa: E402
from mask import mask  # noqa: E402

from agent.mcp_client import mask as mask_record  # noqa: E402  (standard library and rl_common only)
from rl_common.texthash import normalize  # noqa: E402

RESULTS = ac.REPO / "results" / "agent"
SPANS = "aws/spans"
RUNTIME = re.compile(r"/aws/bedrock-agentcore/runtimes/rl_agent-[A-Za-z0-9]{10}-live")
GATEWAY = "/APPLICATION_LOGS/rl-tools-"
CASES_GATEWAY = f"{GATEWAY}cases"
LIVE_FUNCTION = "/aws/lambda/rl-tool-live"
PROMPT_FILE = "agent/prompts/system.md"
MARKERS = ("canary-", "<thinking>")
SETTLE = timedelta(minutes=10)  # how long after the stop the logs, spans and metrics are waited for
SAFE = re.compile(r"[A-Za-z0-9_.-]{0,40}")  # a value of the run line that may be shown
CONTROLLED = {  # the logs every triage run writes to
    "the Runtime log of `live`": RUNTIME,
    "the log of the live gateway": re.compile(rf".*{GATEWAY}live"),
    "the spans": re.compile(re.escape(SPANS)),
}
WINDOW, STEP, SHORTEST = 32, 16, 24
METRICS = ("tokens_total", "tool_errors", "escalated")
RUN_LINE = (*METRICS, "limit", "agent_version")
RELEASE, PROMPT_HASH = "gen_ai.agent.version", "rl.prompt_hash"  # what telemetry.install() stamps on a span
# Put on the agent's spans after its filter, by the AWS distribution or by CloudWatch. The values seen on
# 2026-12-23 were metadata only.
ADDED_BY_AWS = frozenset({
    "PlatformType", "aws.genai.span_kind", "aws.genai.token_count_total", "aws.local.environment",
    "aws.local.operation", "aws.local.service", "aws.remote.operation", "aws.remote.resource.identifier",
    "aws.remote.resource.type", "aws.remote.service", "aws.span.kind", "gen_ai.provider.name",
    "http.response.status_code", "telemetry.extended",
})  # fmt: skip
GATEWAY_SPAN = "AgentCore."  # how the names of the gateway's and the policy engine's own spans start
EVIDENCE_ID = re.compile(r"[0-9a-f]{64}")
CODE_VALUE = re.compile(r"[0-9a-f]{40,64}|[a-z_]+")  # a hash or a value of an enum: no text of the model


@dataclass
class Findings:
    """`wrong`: not as decided (exit 1). `unproven`: could not be shown (exit 2)."""

    wrong: list[str] = field(default_factory=list)
    unproven: list[str] = field(default_factory=list)

    def code(self) -> int:
        return 1 if self.wrong else 2 if self.unproven else 0


@dataclass(frozen=True)
class Session:
    session_id: str
    begin: datetime  # begin and end: cut at the sessions around this one, for the run line and the metrics
    end: datetime
    stopped: bool
    search_begin: datetime  # search_begin and search_end: not cut, for the search for text
    search_end: datetime
    complete_at: datetime


# --- the run ----------------------------------------------------------------------------------------


def when(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def find_session(events: list[dict], run_id: str, now: datetime) -> Session:
    """The session of the run and the two times to search, and from when on the logs can be complete."""
    started = [e for e in events if e["event"] == "started" and e.get("run_id") == run_id]
    if len(started) != 1:
        raise ac.ToolError(f"the ledger has {len(started)} sessions for this run, not one")
    sid, start = started[0]["session_id"], when(started[0]["at"])
    stops = [when(e["at"]) for e in events if e["event"] == "stopped" and e["session_id"] == sid]
    stop = stops[0] if stops else now
    end = search_end = min(stop + SETTLE, now)
    begin = search_begin = start - timedelta(minutes=1)
    later = [when(e["at"]) for e in events if e["event"] == "started" and when(e["at"]) > start]
    earlier = [when(e["at"]) for e in events if e["event"] == "stopped" and when(e["at"]) < start]
    if later:
        end = min(end, min(later) - timedelta(seconds=1))
    if earlier:
        begin = max(begin, max(earlier) + timedelta(seconds=1))
    return Session(sid, begin, end, bool(stops), search_begin, search_end, stop + SETTLE)


def read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ac.ToolError(f"{path.parent.name}/{path.name} is missing or not JSON") from None


def read_events(path: Path) -> list[dict]:
    try:
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    except (OSError, ValueError):
        raise ac.ToolError(f"{path.name} is missing or not JSON lines") from None


# --- the forbidden text -----------------------------------------------------------------------------


def plain(text: str) -> str:
    """Lower case, one space for any white space, and no JSON escapes, however often the text was encoded."""
    text = re.sub(r"\\+u([0-9a-fA-F]{4})", lambda match: chr(int(match[1], 16)), text)
    text = re.sub(r"\\+[nrt]", " ", text).replace("\\", "")
    return re.sub(r"\s+", " ", text).lower()


def pieces(text: str) -> set[str]:
    """Windows of each line, so that a part of it is found too, and of each run of short lines joined. A line or
    run of 24 to 31 characters is one piece."""
    found, short = set(), []

    def add(line: str) -> None:
        line = line.strip(" -*#`|>")
        if SHORTEST <= len(line) < WINDOW:
            found.add(line)
        if len(line) >= WINDOW:  # the last window ends with the line
            found.update(line[i:i + WINDOW] for i in (*range(0, len(line) - WINDOW + 1, STEP), len(line) - WINDOW))

    for line in text.splitlines():
        line = plain(line).strip()
        if len(line.strip(" -*#`|>")) >= SHORTEST:
            add(" ".join(short))
            short = []
            add(line)
        elif line:  # a blank line does not end a run: plain() makes one space of it
            short.append(line)  # with its list or table marks, which are in a log that quotes several lines
    add(" ".join(short))
    return found


def strings(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, (dict, list)):
        for item in value.values() if isinstance(value, dict) else value:
            yield from strings(item)


def prompts(repo: Path) -> list[str]:
    """The system prompt of this checkout and every one in its history: `live` can serve an older release."""
    texts = [(repo / PROMPT_FILE).read_text(encoding="utf-8")]

    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=True).stdout.decode("utf-8")

    try:
        texts += [git("show", f"{commit}:{PROMPT_FILE}") for commit in git("log", "--format=%H", "--", PROMPT_FILE).split()]
    except (OSError, subprocess.CalledProcessError, UnicodeDecodeError):
        pass  # the hash of the run decides whether its prompt was among them
    return list(dict.fromkeys(texts))


def forbidden_pieces(prompts: Iterable[str], runbooks: Iterable[str], proposal: dict, evidence: Iterable[str], alert: str) -> dict[str, set[str]]:
    answer = [text for text in strings(proposal) if not CODE_VALUE.fullmatch(text)]
    kinds = {"prompt": prompts, "runbooks": runbooks, "answer": answer, "evidence": evidence}
    # The alert's name is no leak: it is part of the run ID and so of the session ID, which the spans carry.
    return {kind: set().union(*map(pieces, texts)) - {plain(alert)} for kind, texts in kinds.items()}


def search(text: str, forbidden: Mapping[str, set[str]], ignore: str = "") -> dict[str, int]:
    """How many pieces of each kind are in a log. `text` and `ignore` are plain(); a piece in `ignore` is no hit."""
    hits = {kind: sum(piece in text and piece not in ignore for piece in wanted) for kind, wanted in forbidden.items()}
    return {kind: count for kind, count in hits.items() if count}


def check_groups(logs: Mapping[str, list[str]], ids: set[str], forbidden: Mapping[str, set[str]], schema: str,
                 found: Findings, canaries: Iterable[str] = ()) -> list[str]:
    """One line per log group. `ids`: the session ID and the trace IDs. `schema`: the tool descriptions, which a
    gateway logs when the agent lists the tools; they share a phrase with a runbook."""
    lines, controlled = [], set()
    markers = [*MARKERS, *(plain(canary) for canary in canaries)]
    for name, messages in sorted(logs.items()):
        raw = "\n".join(messages)
        # A logged URL holds its text percent-encoded, and with `+` for a space after quote_plus.
        forms = list(dict.fromkeys((raw, unquote(raw), unquote_plus(raw))))
        text = plain(raw)
        decoded = "\n".join(map(plain, forms))
        control = any(value.lower() in text for value in ids)
        if control:
            controlled.add(name)
        # The records in Git are masked, the logs may not be: search what was written and what mask() makes of it.
        haystack = "\n".join([decoded, *(plain(mask_record(form)) for form in forms)])
        hits = search(haystack, forbidden, plain(schema) if GATEWAY in name else "")
        if CASES_GATEWAY in name:
            hits.pop("runbooks", None)
        if number := sum(marker in decoded for marker in markers):
            hits["marker"] = number
        if hits:
            found.wrong.append(f"{name} holds forbidden text: {counts(hits)}")
        seen = "found" if control else "NOT FOUND" if messages else "-"
        lines.append(f"  {name}: {len(messages)} events, control {seen}, forbidden pieces {counts(hits)}")
    for label, pattern in CONTROLLED.items():
        if not any(pattern.fullmatch(name) for name in controlled):
            found.unproven.append(f"{label}: neither the session ID nor the trace ID is there, so the search proves nothing")
    return lines


def has_body(message: str) -> bool:
    try:
        record = json.loads(message)
    except ValueError:
        return False
    return isinstance(record, dict) and "body" in record


def counts(hits: Mapping[str, int]) -> str:
    return ", ".join(f"{kind} {count}" for kind, count in hits.items()) or "none"


# --- the spans, the run line and the metrics --------------------------------------------------------


def parse_spans(messages: list[str], found: Findings) -> list[dict]:
    spans = []
    for message in messages:
        try:
            span = json.loads(message)
        except ValueError:
            span = None
        if isinstance(span, dict):
            spans.append(span)
        else:
            found.wrong.append(f"{SPANS} has an event that is not a JSON object")
    return spans


def attributes(span: dict) -> dict:
    value = span.get("attributes")
    return value if isinstance(value, dict) else {}


def run_spans(spans: list[dict], sid: str) -> tuple[set[str], list[dict]]:
    """The trace IDs of the session, and every span of the session or of these traces."""
    traces = {s["traceId"] for s in spans if attributes(s).get("session.id") == sid and s.get("traceId")}
    return traces, [s for s in spans if attributes(s).get("session.id") == sid or s.get("traceId") in traces]


def check_spans(spans: list[dict], allowed: frozenset[str], span_name: re.Pattern, other: str, meta: dict,
                found: Findings) -> list[str]:
    """`spans`: from run_spans(). A name that is not allowed is counted and not shown: it can be model output."""
    ours = [s for s in spans if PROMPT_HASH in attributes(s)]
    rest = [s for s in spans if PROMPT_HASH not in attributes(s)]
    if not ours:
        found.unproven.append("no span of the agent in the session")
        return ["spans of the agent: 0"]
    foreign = sum(not str(s.get("name")).startswith(GATEWAY_SPAN) for s in rest)
    if foreign:
        found.wrong.append(f"{foreign} spans are neither the gateway's nor stamped by the agent's filter")
    bad_names = sum(s.get("name") != other and not span_name.fullmatch(str(s.get("name"))) for s in ours)
    if bad_names:
        found.wrong.append(f"{bad_names} span names are not on the allow-list")
    for part in ("events", "links"):
        if number := sum(bool(s.get(part)) for s in ours):
            found.wrong.append(f"{number} spans of the agent have {part}")
    names = {name for s in ours for name in attributes(s)}
    unknown = names - allowed - {RELEASE, PROMPT_HASH} - ADDED_BY_AWS
    if unknown:
        shown = sorted(name if re.fullmatch(r"[A-Za-z0-9_.]{1,64}", name) else "?" for name in unknown)
        found.wrong.append(f"span attributes that are not on the allow-list: {', '.join(shown)}")
    for key, label in ((RELEASE, "release"), (PROMPT_HASH, "prompt_hash")):
        if {attributes(s).get(key) for s in ours} != {meta.get(label)}:
            found.wrong.append(f"the {label} on the spans is not the recorded one")
    return [f"spans of the agent: {len(ours)}, of the gateway: {len(rest) - foreign}; "
            f"attributes added by AWS after the filter: {len(names & ADDED_BY_AWS)}"]


def shown(value: object) -> str:
    """A value from a log, for the output: a number, a truth value, null or a short code. Anything else is hidden."""
    if isinstance(value, str) and not SAFE.fullmatch(value) or isinstance(value, (dict, list)):
        return "<not shown>"
    return json.dumps(value)


def check_run_line(messages: list[str], meta: dict, found: Findings) -> tuple[list[str], dict | None]:
    lines = []
    for message in messages:
        try:
            line = json.loads(message)
        except ValueError:
            continue
        if isinstance(line, dict) and "tokens_total" in line:
            lines.append(line)
    if len(lines) != 1:
        found.wrong.append(f"{len(lines)} run lines, not one")
        return [], None
    if set(lines[0]) != set(RUN_LINE):
        found.wrong.append("the run line has other fields than agent/telemetry.py writes")
    if lines[0].get("agent_version") != meta.get("release"):
        found.wrong.append("the release in the run line is not the recorded one")
    return ["run line: " + ", ".join(f"{key} {shown(lines[0].get(key))}" for key in RUN_LINE)], lines[0]


def check_metrics(sums: Mapping[str, list[float]], line: dict | None, found: Findings) -> list[str]:
    """`sums`: the sum of each data point. `escalated` has none after a run that did not escalate."""
    for metric in METRICS:
        if not sums[metric] and not (metric == "escalated" and line and line.get("escalated") is False):
            found.unproven.append(f"the metric {metric} has no data; it can take some minutes")
    return ["metrics: " + ", ".join(f"{metric} {sum(sums[metric]):g}" for metric in METRICS)]


# --- AWS, reads only --------------------------------------------------------------------------------


def fetch_logs(logs, begin: datetime, end: datetime, found: Findings, only: re.Pattern | None = None) -> dict[str, list[str]]:
    """The messages of every log group, or of those that `only` matches. A group that cannot be read is unproven."""
    groups = [group["logGroupName"] for page in logs.get_paginator("describe_log_groups").paginate() for group in page["logGroups"]]
    period = {"startTime": int(begin.timestamp() * 1000), "endTime": int(end.timestamp() * 1000)}

    def fetch(name: str) -> list[str] | None:
        try:
            pages = logs.get_paginator("filter_log_events").paginate(logGroupName=name, **period)
            return [event["message"] for page in pages for event in page["events"]]
        except Exception as error:  # noqa: BLE001 - an AWS error is reported by its code, anything else is a bug
            code = ac.aws_error(error)
            if not code:
                raise
            found.unproven.append(f"{name} could not be read ({code}), so it was not searched")
            return None

    names = [name for name in groups if not only or only.fullmatch(name)]
    with ThreadPoolExecutor(4) as pool:
        return {name: messages for name, messages in zip(names, pool.map(fetch, names)) if messages is not None}


def fetch_evidence(s3, account: str, ids: list[str], found: Findings) -> list[str]:
    """The texts the live tool stored: every evidence ID of the run has one, a runbook's too."""
    texts = []
    for key in ids:
        try:
            answer = s3.get_object(Bucket=f"rl-evidence-{account}-{ac.REGION}", Key=f"live/{key}.txt", ExpectedBucketOwner=account)
            texts.append(answer["Body"].read().decode("utf-8", "replace"))
        except Exception as error:  # noqa: BLE001 - an AWS error is reported by its code, anything else is a bug
            code = ac.aws_error(error)
            if not code:
                raise
            found.unproven.append(f"evidence {key[:8]} could not be read ({code}), so it was not searched")
    return texts


def fetch_metrics(cloudwatch, begin: datetime, end: datetime) -> dict[str, list[float]]:
    return {metric: [point["Sum"] for point in cloudwatch.get_metric_statistics(
        Namespace="RL/Agent", MetricName=metric, StartTime=begin, EndTime=end, Period=60, Statistics=["Sum"])["Datapoints"]]
        for metric in METRICS}


def check(session, run_id: str, telemetry, results: Path, now: datetime, out, canaries: Iterable[str] = ()) -> Findings:
    """All checks of one run. `telemetry`: the module agent.telemetry."""
    found = Findings()
    run = find_session(read_events(results / "sessions.jsonl"), run_id, now)
    evidence, proposal, meta = (read_json(results / run_id / f"{name}.json") for name in ("evidence", "proposal", "meta"))
    out(f"run {run_id}, searched {run.search_begin:%Y-%m-%d %H:%M:%S} to {run.search_end:%H:%M:%S} UTC")
    if not run.stopped:
        found.wrong.append("the ledger has no `stopped` line for the session")
    if now < run.complete_at:
        found.unproven.append(f"the logs may not be complete yet: run this again after {run.complete_at:%H:%M:%S} UTC")
    current = read_json(ac.REPO / "agent" / "release.json")
    same = (current.get("version"), current.get("prompt_hash")) == (meta.get("release"), meta.get("prompt_hash"))
    out(f"recorded release {meta.get('release')}, {'the same as' if same else 'NOT the one'} in agent/release.json")

    ids = [value for value in evidence.get("evidence_ids") or [] if EVIDENCE_ID.fullmatch(str(value))]
    if len(ids) != len(evidence.get("evidence_ids") or []):
        found.unproven.append("evidence.json has an evidence ID that is not one")
    texts = []
    if ids:
        account = session.client("sts").get_caller_identity()["Account"]
        texts = fetch_evidence(session.client("s3"), account, ids, found)
    calls = evidence.get("tool_calls") or []
    if not any(str(call.get("tool")).endswith("get_evidence") and "error" not in call for call in calls):
        found.unproven.append("the run read no evidence of the node, so the search says nothing about evidence text")
    elif not ids:
        found.unproven.append("the run read evidence, but evidence.json has no evidence ID")
    if any(not pieces(text) for text in texts):
        found.unproven.append("an evidence text has no line or run of lines long enough to search for")
    versions = prompts(ac.REPO)
    if meta.get("prompt_hash") not in {hashlib.sha256(normalize(text.encode("utf-8"))).hexdigest() for text in versions}:
        found.unproven.append("the prompt of the run is neither in this checkout nor in its history")
    runbooks = [path.read_text(encoding="utf-8") for path in sorted((ac.REPO / "gateway" / "runbooks").glob("*.md"))]
    forbidden = forbidden_pieces(versions, runbooks, proposal, texts, str(evidence.get("alert")))
    out("pieces to look for: " + ", ".join(f"{kind} {len(wanted)}" for kind, wanted in forbidden.items()))

    if session.client("bedrock").get_model_invocation_logging_configuration().get("loggingConfig"):
        found.wrong.append("Bedrock model invocation logging is on")
    logs_client = session.client("logs")
    logs = fetch_logs(logs_client, run.search_begin, run.search_end, found)
    traces, spans = run_spans(parse_spans(logs.get(SPANS, []), found), run.session_id)
    schema = (ac.REPO / "gateway" / "tools.schema.json").read_text(encoding="utf-8")
    lines = check_groups(logs, {run.session_id, *traces}, forbidden, schema, found, canaries)
    if any(has_body(message) for name, messages in logs.items() if name.endswith(f"{GATEWAY}live") for message in messages):
        found.wrong.append("the log of the live gateway has a message body")
    if calls and not logs.get(LIVE_FUNCTION):
        found.unproven.append(f"{LIVE_FUNCTION} has no event, though the run called tools")
    lines += check_spans(spans, telemetry.SPAN_ATTRIBUTES, telemetry.SPAN_NAME, telemetry.OTHER, meta, found)
    own = fetch_logs(logs_client, run.begin, run.end, found, only=RUNTIME)
    line_text, line = check_run_line([message for messages in own.values() for message in messages], meta, found)
    lines += line_text
    lines += check_metrics(fetch_metrics(session.client("cloudwatch"), run.begin, run.end), line, found)
    for text in lines:
        out(text)
    return found


def main(argv: list[str] | None = None, session_factory=None, telemetry=None, results: Path = RESULTS,
         now: datetime | None = None, out=print) -> int:
    top = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    top.add_argument("run_id", help="name of the folder in results/agent/")
    top.add_argument("--profile", default="default", help="AWS profile, read-only is enough (default: %(default)s)")
    top.add_argument("--canary", action="append", default=[], metavar="TEXT", help="a further text that must be in no log")
    args = top.parse_args(argv)

    def say(text: str) -> None:
        out(mask(text))

    try:
        if not ac.RUN_ID.fullmatch(args.run_id):
            raise ac.ToolError("the run ID has letters, digits, `_`, `.` and `-` only, up to 41 characters")
        if telemetry is None:  # not in requirements-ci.txt. The import changes nothing; only install() does.
            from agent import telemetry
        if session_factory is None:
            import boto3

            session_factory = boto3.Session
        session = session_factory(profile_name=args.profile, region_name=ac.REGION)
        found = check(session, args.run_id, telemetry, results, now or datetime.now(timezone.utc), say, args.canary)
    except ac.ToolError as error:
        say(f"NOT PROVEN: {error}")
        return 2
    except Exception as error:  # noqa: BLE001 - an AWS error is reported by its code, anything else is a bug
        code = ac.aws_error(error)
        # Only the type of anything else: its message or a traceback could quote a log or the evidence.
        say(f"NOT PROVEN: AWS error {code}" if code else f"NOT PROVEN: the check failed with {type(error).__name__}")
        return 2
    for text in found.wrong:
        say(f"WRONG: {text}")
    for text in found.unproven:
        say(f"NOT PROVEN: {text}")
    say(("RESULT: as decided", "RESULT: not as decided", "RESULT: not proven")[found.code()])
    return found.code()


if __name__ == "__main__":
    sys.exit(main())

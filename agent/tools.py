"""The tools of the agent loop: the two tools of the cases gateway and report_triage (Phase A7).

The model sees `get_evidence` (profile, optional pod) and `get_runbook` (alert), taken from
gateway/tools.schema.json without `source` (decisions T3, S3). The code writes
`source = "case:<number>"` into every call, over whatever the model sent, so the model never
chooses where evidence comes from and never sees the case number. Nothing else is reachable: a
request for any other tool name ends the run as escalate (agent.local).

Two backends answer a call with the same body:

- GatewayTools  the cases gateway over MCP (agent.mcp_client), every request signed as the profile.
                Live runs.
- LocalGateway  the checks, files and preparation of the cases Lambda on the repository's cases/
                tree and runbooks. Replay, tests and offline runs. A test compares it with the
                handler for every case, profile and alert, so a replay of a gateway run sends the
                model the same text.

ToolRunner, one per run, sends the calls and checks every answer:
- a success must be exactly {text, evidence_id, truncated}, with evidence_id the sha256 of text (S2);
- an expected error {error, retryable} goes back to the model (S4);
- anything else ends the run (GatewayError, then escalate).
It remembers each evidence ID it returned, which is what the evidence ID check of the answer
compares against, and where each call went: the run log of the A7 checkpoint.
"""

from __future__ import annotations

import contextlib
import copy
import importlib.util
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING

from agent import answer, mcp_client
from rl_common import schema
from rl_common.errors import ToolError, error_body, is_error
from rl_common.evidence import prepare

if TYPE_CHECKING:  # the Runtime has no cases/ and no corpus module: only the cases backend needs them
    from agent.corpus import CaseEntry

REPO = Path(__file__).resolve().parents[1]
TOOLS_SCHEMA = REPO / "gateway" / "tools.schema.json"
BUILD_RUNBOOK_MAP = REPO / "tools" / "build_runbook_map.py"

REPORT = "report_triage"
GET_EVIDENCE = "get_evidence"
GET_RUNBOOK = "get_runbook"
CODE_ARGUMENTS = ("source",)  # set by the code in every call, never in the model's tool spec
SOURCE = re.compile(r"case:(c[0-9]{3})")  # the cases function's own source rule
REPORT_DESCRIPTION = "Report the final triage answer. Call it exactly once, as the last step."


class GatewayError(Exception):
    """The gateway answered neither a valid result nor an expected error: the run ends as escalate."""


def report_input_schema() -> dict:
    """Schema 2 without the fields the code sets. Nova accepts only type, properties and required at
    the top level of a tool input schema (Brief 5 decision M2), so the conditional rules of
    rl_common.schema stay on our side and run in answer.finalize()."""
    full = schema.PROPOSAL_SCHEMA
    properties = {k: copy.deepcopy(v) for k, v in full["properties"].items() if k not in answer.CODE_FIELDS}
    required = [k for k in full["required"] if k not in answer.CODE_FIELDS]
    return {"type": "object", "properties": properties, "required": required}


def report_spec() -> dict:
    return {"toolSpec": {"name": REPORT, "description": REPORT_DESCRIPTION, "inputSchema": {"json": report_input_schema()}}}


def gateway_specs(path: Path = TOOLS_SCHEMA) -> list[dict]:
    """The Converse tool specs of the gateway's tools: the schema file without the code's arguments."""
    specs = []
    for tool in json.loads(Path(path).read_text(encoding="utf-8"))["tools"]:
        input_schema = copy.deepcopy(tool["inputSchema"])
        for name in CODE_ARGUMENTS:
            input_schema["properties"].pop(name, None)
        input_schema["required"] = [name for name in input_schema["required"] if name not in CODE_ARGUMENTS]
        specs.append({"toolSpec": {"name": tool["name"], "description": tool["description"], "inputSchema": {"json": input_schema}}})
    return specs


def gateway_tool_names() -> set[str]:
    return {spec["toolSpec"]["name"] for spec in gateway_specs()}


def runbook_text(alert: str, entry: dict[str, str]) -> str:
    """The text get_runbook prepares, as gateway/functions/cases/handler.py builds it."""
    return f"Runbook for alert {alert}\nURL: {entry['url']}\n\n{entry['text']}"


class LocalGateway:
    """The cases gateway without AWS: same input checks, same files, same preparation and bodies."""

    endpoint = "local"

    def __init__(self, cases_dir: Path | None = None):
        from agent.corpus import CASES_DIR, load_case_map
        from gateway.functions import tool_input

        cases_dir = CASES_DIR if cases_dir is None else cases_dir
        self._tool_input = tool_input
        self.cases_dir = Path(cases_dir)
        self._cases = {entry.number: entry.case for entry in load_case_map(self.cases_dir).values()}
        self._schemas = tool_input.load_tools()
        self._runbooks: dict[str, dict[str, str]] | None = None

    def call(self, tool: str, arguments: dict) -> dict:
        try:
            if tool not in self._schemas:
                raise ToolError("unknown_tool")
            checked = self._tool_input.check_arguments(arguments, self._schemas[tool], lambda v: SOURCE.fullmatch(v) is not None)
            if tool == GET_EVIDENCE:
                case = self._cases.get(SOURCE.fullmatch(checked["source"]).group(1))
                if case is None:
                    raise ToolError("not_found")
                text = (self.cases_dir / case / f"{checked['profile']}.txt").read_text(encoding="utf-8")
            else:
                entry = self.runbooks().get(checked["alert"])
                if entry is None:
                    raise ToolError("not_found")
                text = runbook_text(checked["alert"], entry)
        except ToolError as err:
            return err.body()
        return prepare(text).result()

    def runbooks(self) -> dict[str, dict[str, str]]:
        """The runbook map, built in-process by tools/build_runbook_map.py as the zip build does."""
        if self._runbooks is None:
            spec = importlib.util.spec_from_file_location("build_runbook_map", BUILD_RUNBOOK_MAP)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            self._runbooks = module.build()
        return self._runbooks


class GatewayTools:
    """The cases gateway over MCP, signed as the profile. A context manager: one connection per run
    or evaluation. The MCP client is asynchronous; a blocking portal runs it in its own thread, so
    the Converse loop stays synchronous. anyio, mcp and the proxy are imported here only."""

    def __init__(self, endpoint: str | None, profile: str | None = "rl-triage", kind: str = mcp_client.TARGET):
        self.endpoint = mcp_client.check_endpoint(endpoint, kind)
        self.profile = profile
        self.kind = kind
        self._stack: contextlib.ExitStack | None = None

    def __enter__(self) -> GatewayTools:
        from anyio.from_thread import start_blocking_portal

        with contextlib.ExitStack() as stack:
            self._portal = stack.enter_context(start_blocking_portal())
            connection = self._portal.wrap_async_context_manager(mcp_client.connect(self.endpoint, self.profile, kind=self.kind))
            self._client = stack.enter_context(connection)
            names = sorted(tool.name for tool in self._portal.call(self._client.list_tools).tools)
            problem = mcp_client.tool_list_problem(names, target=self.kind)
            if problem:
                raise GatewayError(f"the gateway serves {problem}")
            self._stack = stack.pop_all()
        return self

    def __exit__(self, *exc_info) -> None:
        if self._stack is not None:
            self._stack.close()
            self._stack = None

    def call(self, tool: str, arguments: dict) -> dict:
        try:
            result = self._portal.call(self._client.call_tool, f"{self.kind}___{tool}", arguments)
        except Exception as exc:  # noqa: BLE001 - a JSON-RPC error ends the run; anything else stops it
            error = mcp_client.rpc_error(exc)
            if error is None:
                raise
            raise GatewayError(mcp_client.mask(f"JSON-RPC error {error[0]}: {error[1]}")) from None
        try:
            return mcp_client.result_body(result)
        except mcp_client.CheckFailed as exc:
            raise GatewayError(mcp_client.mask(str(exc))) from None

    def submit(self, proposal: dict) -> dict:
        """Hand a checked proposal to the approval workflow (agent.submit). Never a tool of the model."""
        result = self._portal.call(self._client.call_tool, mcp_client.OPTIONAL_TOOLS[0], proposal)
        return mcp_client.result_body(result)


class ToolRunner:
    """Runs the model's tool calls for one case: sets `source`, checks the answer, keeps the run log."""

    def __init__(self, entry: CaseEntry, backend):
        self.entry = entry
        self.backend = backend
        self.returned: dict[str, str] = {}  # "<tool>:<profile or alert>" -> evidence ID
        self.calls: list[dict] = []  # the run log: tool, arguments as sent, endpoint, evidence ID or error

    def run(self, name: str, model_input: object) -> str:
        """The tool result text for the model. Raises GatewayError for an answer that is neither."""
        if not isinstance(model_input, dict):
            # The gateway takes an object only; nothing is sent and the model gets what the function says.
            body, arguments, endpoint = error_body("bad_input"), model_input, None
        else:
            arguments = {**model_input, "source": self.entry.source}  # S3: over whatever the model sent
            body, endpoint = self.backend.call(name, arguments), self.backend.endpoint
        record = {"tool": name, "arguments": arguments, "endpoint": endpoint}
        if is_error(body):
            record["error"] = body["error"]
        else:
            try:
                mcp_client.check_body(body)
            except mcp_client.CheckFailed as exc:
                raise GatewayError(f"{name}: {exc}") from None
            key = arguments.get("profile") if name == GET_EVIDENCE else arguments.get("alert")
            self.returned[f"{name}:{key}"] = body["evidence_id"]
            record["evidence_id"] = body["evidence_id"]
        self.calls.append(record)
        return json.dumps(body, ensure_ascii=False)

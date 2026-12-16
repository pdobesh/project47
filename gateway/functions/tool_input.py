"""Tool name and input checks shared by the tool functions (decisions T3, T4, S5).

The gateway calls a Lambda target with the tool's arguments as the event. The tool's name arrives in
context.client_context.custom["bedrockAgentCoreToolName"] as "<target>___<tool>", for example
"cases___get_evidence" (decision T4). A function serves one target: another target prefix, an
unknown tool or a missing name is `unknown_tool`.

The arguments are checked against gateway/tools.schema.json, the one tool schema (T3), plus the rules
that JSON cannot carry there (S5), all with re.fullmatch:
  source   the gateway's own rule, passed in by the function: case:cNNN on cases, live on live
  profile  one of the five rl-evidence profiles
  pod      [a-z0-9-]{1,63}
  alert    the alert pattern of proposal schema 2
`source` is checked first, then the arguments in schema order. A missing required argument, a value
that is not a string or a value that breaks its rule gives that argument's code (bad_source,
bad_profile, bad_pod, bad_alert). An event that is not an object, or that carries an argument the
schema does not list, is bad_input. Nothing is corrected or dropped: the check passes or the call ends
with an error body.

Standard library only: this module goes into the Lambda zip (decision T5).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable
from pathlib import Path

from rl_common.errors import ToolError
from rl_common.evidence import PROFILES
from rl_common.schema import ALERT_PATTERN

SCHEMA_PATH = Path(__file__).resolve().parents[1] / "tools.schema.json"
TOOL_NAME_KEY = "bedrockAgentCoreToolName"
SEPARATOR = "___"

POD = re.compile(r"[a-z0-9-]{1,63}")
ALERT = re.compile(ALERT_PATTERN)

# The error code for each argument, and the rule of each argument except source (the function's own).
ARGUMENT_ERRORS = {"source": "bad_source", "profile": "bad_profile", "pod": "bad_pod", "alert": "bad_alert"}
RULES: dict[str, Callable[[str], bool]] = {
    "profile": lambda value: value in PROFILES,
    "pod": lambda value: POD.fullmatch(value) is not None,
    "alert": lambda value: ALERT.fullmatch(value) is not None,
}


def load_tools(path: Path = SCHEMA_PATH) -> dict[str, dict]:
    """Tool name -> its inputSchema, from the tool schema file."""
    document = json.loads(Path(path).read_text(encoding="utf-8"))
    tools = {tool["name"]: tool["inputSchema"] for tool in document["tools"]}
    for name, schema in tools.items():
        for argument, spec in schema["properties"].items():
            if argument not in ARGUMENT_ERRORS or spec.get("type") != "string":
                raise ValueError(f"{name}.{argument}: no input rule for this argument")
    return tools


def tool_name(context: object, target: str, served: Iterable[str]) -> str:
    """The tool the gateway asks for, without its target prefix. Raises ToolError("unknown_tool")."""
    custom = getattr(getattr(context, "client_context", None), "custom", None)
    full = custom.get(TOOL_NAME_KEY) if isinstance(custom, dict) else None
    if not isinstance(full, str):
        raise ToolError("unknown_tool")
    prefix, separator, name = full.partition(SEPARATOR)
    if not separator or prefix != target or name not in set(served):
        raise ToolError("unknown_tool")
    return name


def check_arguments(event: object, schema: dict, source_ok: Callable[[str], bool]) -> dict[str, str]:
    """The checked arguments of one call. Raises ToolError with the code of the first argument that fails."""
    if not isinstance(event, dict):
        raise ToolError("bad_input")
    properties: dict = schema["properties"]
    if any(key not in properties for key in event):
        raise ToolError("bad_input")
    required = set(schema.get("required", ()))
    rules = {**RULES, "source": source_ok}
    checked: dict[str, str] = {}
    for argument in sorted(properties, key=lambda name: name != "source"):
        if argument not in event:
            if argument in required:
                raise ToolError(ARGUMENT_ERRORS[argument])
            continue
        value = event[argument]
        if not isinstance(value, str) or not rules[argument](value):
            raise ToolError(ARGUMENT_ERRORS[argument])
        checked[argument] = value
    return checked

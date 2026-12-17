"""The gateway tools as Strands tools (decisions A3 and A6).

    tools = build(runner, on_gateway_error)

The tool specs are the ones of gateway/tools.schema.json without the code's arguments (agent.tools.
gateway_specs): a new tool in the gateway file does not reach the model by itself unless the manifest
test in this package lists it. Every call goes through agent.tools.ToolRunner, which writes `source`
into the arguments over whatever the model sent (CLAUDE.md: the model never chooses `source`), checks
the answer (text, evidence ID, truncated) and keeps the run log.

An expected error {error, retryable} goes back to the model as the tool result. An answer that is
neither a valid result nor an expected error is a GatewayError: it stops the run through
`on_gateway_error` and the model gets "The run has stopped.", so the run ends as escalate with the
reason `gateway_error` (agent.limits.REASONS).
"""

from __future__ import annotations

from collections.abc import Callable

from agent import mcp_client, tools
from strands.tools import PythonAgentTool

STOPPED = "The run has stopped."


def stopped(tool_use: dict) -> dict:
    return {"toolUseId": tool_use["toolUseId"], "status": "error", "content": [{"text": STOPPED}]}


def build(runner: tools.ToolRunner, on_gateway_error: Callable[[object, str], None]) -> list[PythonAgentTool]:
    """One Strands tool per gateway tool. `on_gateway_error(agent, detail)` ends the run; the detail
    is masked and never holds evidence text."""

    def make(spec: dict) -> PythonAgentTool:
        name = spec["name"]

        def run(tool_use: dict, **state) -> dict:
            try:
                text = runner.run(name, tool_use.get("input"))
            except tools.GatewayError as error:
                on_gateway_error(state.get("agent"), mcp_client.mask(str(error)))
                return stopped(tool_use)
            except Exception as error:  # noqa: BLE001 - Strands would log the message and show it to the model
                on_gateway_error(state.get("agent"), type(error).__name__)  # the type only: the text may name a host
                return stopped(tool_use)
            return {"toolUseId": tool_use["toolUseId"], "status": "success", "content": [{"text": text}]}

        return PythonAgentTool(name, spec, run)

    return [make(item["toolSpec"]) for item in tools.gateway_specs()]

"""The triage agent of Brief 5, moved here in Phase A2b and converted to proposal schema 2.

local.py runs the Converse loop, bedrock.py talks to Bedrock (live, record, replay), tools.py serves
the tools of the cases gateway (through the gateway, or locally for replays), corpus.py reads the
cases and their map, answer.py checks the model's report. Phase A6 added the MCP client
(mcp_client.py), and Phase A7 moved the evidence tools behind the cases gateway.
"""

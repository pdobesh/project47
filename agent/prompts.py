"""The system prompt of the triage agent, read from agent/prompts/system.md (decision A3).

The file is in the zip next to this module; its hash (rl_common.texthash) is `prompt_hash` of
release.json and RL_PROMPT_HASH of the Runtime. A test hashes a CRLF copy and expects the same value.
"""

from __future__ import annotations

from pathlib import Path

from rl_common.texthash import file_sha256, normalize

PROMPT_DIR = Path(__file__).resolve().parent / "prompts"
SYSTEM_FILE = PROMPT_DIR / "system.md"


def system_prompt(path: Path = SYSTEM_FILE) -> str:
    return normalize(Path(path).read_bytes()).decode("utf-8")


def prompt_hash(path: Path = SYSTEM_FILE) -> str:
    return file_sha256(path)

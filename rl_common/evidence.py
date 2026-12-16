"""Turn one raw tool text into the result a tool returns: redact, cut, hash (decisions S2 and S4).

Every tool result goes through prepare() inside the tool function, before it is returned (CLAUDE.md,
agent and tool rules). The steps, in this order:

1. redact()     secrets and e-mail addresses become [REDACTED:<kind>]. Redaction runs before the
                cut, so a cut can never leave half a secret behind.
2. line ends    CRLF and CR become LF and a final line break is dropped, so the same evidence gives
                the same ID on Windows and in Lambda.
3. cut          a line longer than 1,000 characters is cut with a marker. A text longer than 4,000
                characters keeps whole lines from the start (up to 2,900 characters) and from the
                end (up to 1,000), with one marker line in between. The result is never longer than
                4,000 characters. `truncated` is true if any of this removed something.
4. evidence ID  sha256 over the UTF-8 bytes of exactly the text that is returned.

Brief 5 numbered the lines so that an answer could cite them. Schema 2 cites whole results by
evidence ID instead, so the text carries no line numbers.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass, field

from rl_common.redact import redact

# The five profiles of the rl-evidence document (decision X1) and of the Brief 5 case files.
PROFILES = ("node_disk", "node_kernel", "k8s_workload", "k8s_release", "backup_status")
LIMIT_CHARS = 4000
HEAD_CHARS = 2900
TAIL_CHARS = 1000
MAX_LINE_CHARS = 1000


@dataclass(frozen=True)
class Evidence:
    text: str  # exactly what the tool returns
    evidence_id: str
    truncated: bool
    redactions: dict[str, int] = field(default_factory=dict)  # counts per kind; for logs, never the values

    def result(self) -> dict:
        """The success body of a tool result (decision S4)."""
        return {"text": self.text, "evidence_id": self.evidence_id, "truncated": self.truncated}


def evidence_id(text: str) -> str:
    """The evidence ID of a returned text: sha256 over its UTF-8 bytes, lower-case hex."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def prepare(raw: str) -> Evidence:
    """Redact, cut and hash one raw tool text."""
    redacted, counts = redact(raw)
    lines = _lines(redacted)
    capped = [_cap(line) for line in lines]
    kept, cut = _cut(capped)
    text = "\n".join(kept)
    return Evidence(text, evidence_id(text), cut or capped != lines, counts)


def unknown_ids(ids: Iterable[str], returned: Iterable[str]) -> list[str]:
    """The IDs, in order, that no tool returned in this run. Empty means every ID is valid (S2)."""
    seen = set(returned)
    return [i for i in ids if i not in seen]


def _lines(text: str) -> list[str]:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if lines[-1] == "":
        lines.pop()
    return lines


def _cap(line: str) -> str:
    if len(line) <= MAX_LINE_CHARS:
        return line
    return f"{line[:MAX_LINE_CHARS]} [... {len(line) - MAX_LINE_CHARS} characters cut]"


def _cut(lines: list[str]) -> tuple[list[str], bool]:
    if sum(len(line) + 1 for line in lines) - 1 <= LIMIT_CHARS:
        return lines, False
    head: list[str] = []
    size = 0
    for line in lines:
        if size + len(line) + 1 > HEAD_CHARS:
            break
        head.append(line)
        size += len(line) + 1
    tail: list[str] = []
    size = 0
    for line in reversed(lines[len(head) :]):
        if size + len(line) + 1 > TAIL_CHARS:
            break
        tail.append(line)
        size += len(line) + 1
    tail.reverse()
    dropped = lines[len(head) : len(lines) - len(tail)]
    chars = sum(len(line) + 1 for line in dropped)
    marker = f"[... {len(dropped)} lines ({chars} characters) cut ...]"
    return head + [marker] + tail, True

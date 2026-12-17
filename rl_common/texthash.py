"""The one hash of a text file (decision A9): SHA-256 of the UTF-8 bytes after CRLF and CR became LF.

A prompt, a policy or a manifest has the same hash on Windows and on Linux, and in a zip built from
either checkout. `.gitattributes` forces LF too; this function does not rely on it.
"""

from __future__ import annotations

import hashlib
from pathlib import Path


def normalize(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def file_sha256(path: Path | str) -> str:
    return hashlib.sha256(normalize(Path(path).read_bytes())).hexdigest()

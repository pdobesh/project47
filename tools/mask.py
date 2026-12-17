#!/usr/bin/env python3
"""Mask account IDs and a few other identifiers in text before it becomes public.

Job logs, pull request comments and job summaries of this repository are public. Every text a job
with AWS access publishes goes through this filter first:

    terraform show -no-color plan.tfplan > plan.txt
    python tools/mask.py plan.txt > plan.masked.txt

Rules, in this order:
1. Request IDs (a UUID) become `<request-id>`. They go first: the last group of one is twelve digits,
   which the account rule below would otherwise take, leaving the rest of the ID in the text.
2. If MASK_ACCOUNT_ID is set (the OIDC jobs get it from tools/oidc_env.sh, which takes it from the
   secret `ACCOUNT_ID` that GitHub masks in the log), every occurrence of it is replaced, also inside
   longer runs of digits.
3. The random suffix of a tool gateway ID (`rl-tools-<name>-<10 characters>`) becomes `<suffix>`.
4. Every run of exactly 12 digits becomes `<account-id>`.
5. Every run of 13 or more digits becomes `<number>`: it could contain an account ID.
6. Every IPv4 address becomes `<ip>`.

Rules 1, 3 and 6 are the ones `mask()` of agent/mcp_client.py applies to what goes into Git
(PLAN.md decision D5, Brief 6 A6); tools/tests/test_mask.py checks that the patterns are the same.
`::add-mask::` alone is not enough: it hides values in the job log only, not in text sent through the
GitHub API. Standard library only: a job with AWS access installs nothing.
"""

from __future__ import annotations

import os
import re
import sys

REQUEST_ID = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
GATEWAY_ID = re.compile(r"\b(rl-tools-[a-z]+)-[a-z0-9]{10}\b")
ACCOUNT_ID = re.compile(r"(?<!\d)\d{12}(?!\d)")
LONG_NUMBER = re.compile(r"\d{13,}")
IPV4 = re.compile(r"(?<![0-9.])(?:\d{1,3}\.){3}\d{1,3}(?![0-9]|\.[0-9])")
REQUEST_PLACEHOLDER = "<request-id>"
SUFFIX_PLACEHOLDER = "<suffix>"
ACCOUNT_PLACEHOLDER = "<account-id>"
NUMBER_PLACEHOLDER = "<number>"
IP_PLACEHOLDER = "<ip>"


def mask(text: str, account_id: str | None = None) -> str:
    """Return text with request IDs, account IDs, gateway suffixes, long digit runs and addresses replaced."""
    if account_id and not re.fullmatch(r"\d{12}", account_id):
        raise ValueError("MASK_ACCOUNT_ID must be exactly 12 digits")
    text = REQUEST_ID.sub(REQUEST_PLACEHOLDER, text)
    if account_id:
        text = text.replace(account_id, ACCOUNT_PLACEHOLDER)
    text = GATEWAY_ID.sub(rf"\1-{SUFFIX_PLACEHOLDER}", text)
    text = ACCOUNT_ID.sub(ACCOUNT_PLACEHOLDER, text)
    text = LONG_NUMBER.sub(NUMBER_PLACEHOLDER, text)
    return IPV4.sub(IP_PLACEHOLDER, text)


def main(argv: list[str]) -> int:
    account_id = os.environ.get("MASK_ACCOUNT_ID") or None
    if account_id and not re.fullmatch(r"\d{12}", account_id):
        print("mask.py: MASK_ACCOUNT_ID must be exactly 12 digits", file=sys.stderr)
        return 2
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    if not argv:
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        sys.stdout.write(mask(sys.stdin.read(), account_id))
        return 0
    for path in argv:
        with open(path, encoding="utf-8", errors="replace") as handle:
            sys.stdout.write(mask(handle.read(), account_id))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

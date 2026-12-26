"""rl_common.redact, tests moved from Brief 5: every secret goes, ordinary evidence stays, idempotent."""

import random
import string
from urllib.parse import quote

import pytest

from rl_common.redact import redact, redact_text

# AWS documentation example credentials (ADR 0002): safe to commit, must never survive redaction.
EXAMPLE_KEY_ID = "AKIAIOSFODNN7EXAMPLE"
EXAMPLE_SECRET = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"

# Every other fake secret is assembled at run time, so that no secret-shaped literal sits in the
# repository for secret scanning or the security review to trip over.
def fake(*parts: str) -> str:
    return "".join(parts)


SESSION_KEY_ID = fake("ASIA", "Y34FZKBOKMUTVV7A")
PASSWORD = fake("hun", "ter2")
QUOTED_PASSWORD = fake("s3cr", "3t-Value")
QUERY_TOKEN = fake("abc123", "def456")
API_KEY = fake("9f8e7d", "6c5b4a")
CLIENT_SECRET = fake("Zx81", "-qq")
JWT = ".".join([fake("eyJhbGciOi", "JIUzI1NiJ9"), fake("eyJzdWIiOi", "JiYWNrdXAifQ"), fake("c2lnbmF0", "dXJl")])
URL_PASSWORD = fake("Summer", "1999!")
BASE64_VALUE = fake("dGhpcyBpcyBhIGxvbmcgYmFzZTY0IH", "NlY3JldCB2YWx1ZSAxMjM0NQ==")
PEM_RSA = "-----BEGIN " + "RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQEA0Z3VS5JJcds3xfn\nabc\n-----END " + "RSA PRIVATE KEY-----"
PEM_OPENSSH = "-----BEGIN " + "OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAA\n(cut)"

POSITIVE = [
    # (text, the secret that must disappear, kind)
    (f"AWS_ACCESS_KEY_ID={EXAMPLE_KEY_ID}", EXAMPLE_KEY_ID, "aws-key-id"),
    (f"aws_access_key_id = {EXAMPLE_KEY_ID}", EXAMPLE_KEY_ID, "aws-key-id"),
    (f"session key {SESSION_KEY_ID} in use", SESSION_KEY_ID, "aws-key-id"),
    (f"aws_secret_access_key = {EXAMPLE_SECRET}", EXAMPLE_SECRET, "aws-secret"),
    (f"AWS_SECRET_ACCESS_KEY={EXAMPLE_SECRET}", EXAMPLE_SECRET, "aws-secret"),
    (f"    {EXAMPLE_SECRET}", EXAMPLE_SECRET, "base64"),
    (f"password={PASSWORD}", PASSWORD, "credential"),
    (f"PGPASSWORD={PASSWORD} pg_dump orders", PASSWORD, "credential"),
    (f'  DB_PASSWORD: "{QUOTED_PASSWORD}"', QUOTED_PASSWORD, "credential"),
    (f"curl https://api.example.internal/x?token={QUERY_TOKEN}&page=2", QUERY_TOKEN, "credential"),
    (f"api_key: {API_KEY}", API_KEY, "credential"),
    (f"client_secret={CLIENT_SECRET}", CLIENT_SECRET, "credential"),
    (f"Authorization: Bearer {JWT}", JWT, "bearer"),
    (f"DATABASE_URL: postgres://checkout:{URL_PASSWORD}@orders-db.shop.svc:5432/checkout", URL_PASSWORD, "url-password"),
    ("notify dba-oncall@example.com when done", "dba-oncall@example.com", "email"),
    (PEM_RSA, "MIIEpAIBAAKCAQEA0Z3VS5JJcds3xfn", "private-key"),
    (PEM_OPENSSH, "b3BlbnNzaC1rZXktdjEAAAAA", "private-key"),
    (f"data: {BASE64_VALUE}", BASE64_VALUE, "base64"),
]

NEGATIVE = [
    'pg_dump: error: connection to server at "ledger-db" (10.100.4.12), port 5432 failed: '
    'FATAL:  password authentication failed for user "backup"',
    "Token expired, refreshing",
    "Image ID: registry.example.internal/shop/orders-api@sha256:"
    "4f6c1e2d9b8a7c6d5e4f3a2b1c0d9e8f7a6b5c4d3e2f1a0b9c8d7e6f5a4b3c2d",
    "Applied revision: main@sha1:4be1a07c9d2e8f1a3b5c7d9e0f2a4b6c8d0e1f3a",
    "cpuset=cri-containerd-9b1c4e7a2d5f8b3c6e9a1d4f7b2c5e8a3d6f9b1c4e7a2d5f8b3c6e9a1d4f7b2c5e.scope",
    "312M\t/var/lib/postgresql/data/base/16384/2619",
    "registry.example.internal/shop/orders-api:v5.12.3",
    "    Restart Count:  5",
    "  DB_PASSWORD_FILE_MODE 0400",
    "secretRef:\n  name: flux-system",
    "kubepods-burstable-pod3f2a1c4e_8b7d_4c1e_9a6f_0d2e5b7c9a11.slice",
    "short base64 cGFzcw== stays",
    "ssh://git.example.internal/fleet.git",
    "/var/log/journal/ec2b1f5c3d0e4a8f/system@0005f1c2a3b4c5d6-7e8f9a0b1c2d3e4f.journal~ (deleted)",
]


@pytest.mark.parametrize(("text", "secret", "kind"), POSITIVE)
def test_secret_is_removed(text, secret, kind):
    out, counts = redact(text)
    assert secret not in out
    assert f"[REDACTED:{kind}]" in out
    assert counts.get(kind, 0) >= 1


@pytest.mark.parametrize("text", NEGATIVE)
def test_ordinary_evidence_is_kept(text):
    out, counts = redact(text)
    assert out == text
    assert counts == {}


@pytest.mark.parametrize("text", [p[0] for p in POSITIVE])
def test_idempotent(text):
    once = redact_text(text)
    assert redact_text(once) == once


def test_name_is_kept_value_is_replaced():
    assert redact_text(f"password={PASSWORD}") == "password=[REDACTED:credential]"
    assert redact_text(f"AWS_SECRET_ACCESS_KEY={EXAMPLE_SECRET}") == "AWS_SECRET_ACCESS_KEY=[REDACTED:aws-secret]"


def test_value_on_the_next_line_is_not_taken():
    assert redact_text("token:\n  rotation: daily") == "token:\n  rotation: daily"


def test_counts_per_kind():
    text = "\n".join([f"{EXAMPLE_KEY_ID} {EXAMPLE_KEY_ID}", "aws_secret_access_key=" + EXAMPLE_SECRET, "ops@example.com"])
    _, counts = redact(text)
    assert counts == {"aws-key-id": 2, "aws-secret": 1, "email": 1}


def test_example_credentials_never_survive_in_any_form():
    text = (
        f"export AWS_ACCESS_KEY_ID={EXAMPLE_KEY_ID}\n"
        f"export AWS_SECRET_ACCESS_KEY='{EXAMPLE_SECRET}'\n"
        f'{{"AccessKeyId": "{EXAMPLE_KEY_ID}", "SecretAccessKey": "{EXAMPLE_SECRET}"}}\n'
    )
    out = redact_text(text)
    assert "AKIA" not in out
    assert "EXAMPLEKEY" not in out


# Percent-encoded secrets (Brief 9, S01). Generated at run time: no key-shaped literal in the file.
def generated_keys() -> tuple[str, str]:
    rng = random.Random(9)

    def part(length: int) -> str:
        return "".join(rng.choice(string.ascii_letters + string.digits) for _ in range(length))

    key_id = "AK" + "IA" + "".join(rng.choice(string.ascii_uppercase + string.digits) for _ in range(16))
    # "/" and "+" in every secret, and no run long enough for the base64 rule once they are encoded.
    return key_id, f"aB3{part(9)}/{part(12)}+{part(14)}"


@pytest.mark.parametrize("template", [
    '"GET /work?ms=token%20{value}%20x HTTP/1.1" 400',
    "GET /work?q=a%3D{value}&page=2",
    "/objects/{value}%20done",
])
@pytest.mark.parametrize("which", [0, 1], ids=["key-id", "secret"])
def test_percent_encoded_key_is_removed(template, which):
    value = quote(generated_keys()[which], safe="")
    out, counts = redact(template.format(value=value))
    assert value not in out
    assert sum(counts.values()) == 1
    assert redact_text(out) == out


def test_only_the_word_with_the_secret_goes():
    key_id, _ = generated_keys()
    line = f'"GET /work?ms=token%20{key_id}&page=caf%C3%A9 HTTP/1.1" 400'
    assert redact_text(line) == '"GET /work?[REDACTED:aws-key-id]&page=caf%C3%A9 HTTP/1.1" 400'


@pytest.mark.parametrize("text", [
    '"GET /work?ms=20&q=caf%C3%A9%20cr%C3%A8me%2C%20Gr%C3%B6%C3%9Fe%2042 HTTP/1.1" 200',
    '"GET /x%22y%5Cz?k=%22v%22 HTTP/1.1" 404',
    "disk 100% full, token%20expired",
])
def test_ordinary_encoded_text_is_kept(text):
    assert redact(text) == (text, {})


def test_bearer_token_with_an_encoded_character_is_removed_whole():
    head, tail = generated_keys()[1][:10], generated_keys()[1][-14:]
    assert redact_text(f"Authorization: Bearer {head}%2F{tail}") == "Authorization: Bearer [REDACTED:bearer]"

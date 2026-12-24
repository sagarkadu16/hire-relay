"""The parts of the browser login that protect it."""

import base64
import hashlib
from urllib.parse import parse_qs, urlsplit

import pytest

from agent.login import authorize_url, make_pkce, read_code


def test_login_asks_for_a_code_with_pkce_and_our_server():
    url = authorize_url("https://login.example.com", "app", "http://localhost:9000/mcp", "s", "c")
    query = {name: values[0] for name, values in parse_qs(urlsplit(url).query).items()}
    assert query["response_type"] == "code"
    assert query["code_challenge_method"] == "S256"
    assert query["code_challenge"] == "c"
    assert query["resource"] == "http://localhost:9000/mcp"
    # Cognito refuses the login unless every custom scope belongs to that same resource.
    assert query["scope"].split() == [
        "openid",
        "http://localhost:9000/mcp/read",
        "http://localhost:9000/mcp/write",
    ]


def test_pkce_challenge_is_the_hash_of_the_secret():
    verifier, challenge = make_pkce()
    digest = hashlib.sha256(verifier.encode()).digest()
    assert base64.urlsafe_b64decode(challenge + "=") == digest
    assert 43 <= len(verifier) <= 128  # the length the PKCE standard allows


def test_code_is_accepted_only_for_our_own_login_attempt():
    assert read_code({"code": ["abc"], "state": ["s"]}, "s") == "abc"
    for query in ({"code": ["abc"]}, {"code": ["abc"], "state": ["other"]}):
        with pytest.raises(RuntimeError, match="does not match"):
            read_code(query, "s")
    with pytest.raises(RuntimeError, match="access_denied"):
        read_code({"error": ["access_denied"], "state": ["s"]}, "s")

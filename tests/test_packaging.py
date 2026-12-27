"""What the containers rely on."""

import httpx2
import pytest
from fastapi.testclient import TestClient

from agent import conversations
from api.main import app
from tests.test_auth import url as url


def test_health_checks_need_no_login(url):
    assert TestClient(app).get("/health").json() == {"status": "ok"}
    assert httpx2.get(url.replace("/mcp", "/health")).json() == {"status": "ok"}


@pytest.mark.parametrize(
    ("connect_url", "used"),
    [("http://mcp:9000/mcp", "http://mcp:9000/mcp"), ("", "http://localhost:9000/mcp")],
)
def test_the_web_app_can_reach_the_server_at_another_address(monkeypatch, connect_url, used):
    seen = []
    monkeypatch.setenv("MCP_CONNECT_URL", connect_url)
    monkeypatch.setattr(conversations, "Client", lambda url, auth: seen.append(url))
    conversations.connect("token")
    assert seen == [used]

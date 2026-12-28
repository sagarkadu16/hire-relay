import os
import subprocess
import sys

import psycopg
import pytest

# Set before our code is imported, so tests never use the real key from .env.
os.environ["SERVICE_KEY"] = "test-service-key"
os.environ["MCP_SERVER_URL"] = "http://localhost:9000/mcp"
os.environ["COGNITO_REGION"] = "ap-southeast-2"
os.environ["COGNITO_USER_POOL_ID"] = "ap-southeast-2_TEST"
os.environ["COGNITO_CLIENT_ID"] = "test-client"
os.environ["COGNITO_DOMAIN"] = "https://login.example.com"
os.environ["APPROVAL_SIGNING_KEY"] = "test-approval-key-that-is-long-enough"
# Tests must never reach the real channel or the real data. ".invalid" can never exist.
os.environ["SLACK_WEBHOOK_URL"] = "https://slack.invalid/secret-path"
os.environ["POSTGRES_DB"] = "recruiting_test"
os.environ["GOOGLE_SERVICE_ACCOUNT_FILE"] = "/nonexistent/key.json"
os.environ["TRACKING_SHEET_ID"] = "test-sheet"
# Empty values also win over .env, so tests never send traces.
os.environ["LANGFUSE_PUBLIC_KEY"] = os.environ["LANGFUSE_SECRET_KEY"] = ""
os.environ["TRACE_CONTENT"] = ""


@pytest.fixture(autouse=True)
def fresh_rate_limit():
    """Tests share a few pretend users, who would otherwise reach the limit together."""
    from mcp_server import limits

    limits._calls.clear()


@pytest.fixture(scope="session")
def database():
    """A new database built by the real migrations, and removed afterwards."""
    from mcp_server.db import engine  # only after the settings above

    url = engine.url
    assert url.database == "recruiting_test"
    admin = psycopg.connect(
        host=url.host,
        port=url.port,
        user=url.username,
        password=url.password,
        dbname="postgres",
        autocommit=True,
    )
    with admin:
        admin.execute("DROP DATABASE IF EXISTS recruiting_test WITH (FORCE)")
        admin.execute("CREATE DATABASE recruiting_test")
        # A separate process, because Alembic changes this one's logging settings.
        for command in (["upgrade", "head"], ["check"]):
            subprocess.run([sys.executable, "-m", "alembic", *command], check=True)
        yield
        engine.dispose()
        admin.execute("DROP DATABASE recruiting_test WITH (FORCE)")

"""Copy your keys from .env to AWS Secrets Manager. This changes AWS, so run it yourself:

uv run python -m infra.set_secrets

Containers read secrets only when they start, so do this before starting the real app.
"""

import json
import os
import tempfile
from pathlib import Path

from dotenv import load_dotenv

from infra.aws_cli import aws, outputs
from infra.settings import MCP_SETTINGS, WEB_SETTINGS

OPTIONAL = ("LANGFUSE_", "OPENROUTER_MODEL")


def main() -> None:
    load_dotenv()
    if path := os.environ.get("GOOGLE_SERVICE_ACCOUNT_FILE"):
        # Read and written again, so a broken file stops here and not on AWS.
        key = json.loads(Path(path).expanduser().read_text())
        os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"] = json.dumps(key)

    found = outputs("RecruitingMcpData")
    for output, names in (("WebSettingsArn", WEB_SETTINGS), ("McpSettingsArn", MCP_SETTINGS)):
        values = {name: os.environ.get(name, "") for name in names}
        if missing := [n for n, v in values.items() if not v and not n.startswith(OPTIONAL)]:
            raise SystemExit(f"Set these in .env first: {', '.join(missing)}")
        # A file only you can read, deleted right after the call. An argument would show the
        # keys to every program on this machine.
        with tempfile.NamedTemporaryFile("w", suffix=".json") as file:
            json.dump({"SecretId": found[output], "SecretString": json.dumps(values)}, file)
            file.flush()
            aws("secretsmanager", "put-secret-value", "--cli-input-json", f"file://{file.name}")
        print(f"Saved: {', '.join(names)}")


if __name__ == "__main__":
    main()

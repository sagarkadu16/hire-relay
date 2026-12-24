"""Create the three test users. This changes AWS, so run it yourself after deploying:

uv run python -m infra.create_users

It asks for each password without showing it. Safe to run again, for example to reset one.
"""

import getpass
import json
import os
import subprocess
import sys
import tempfile

from dotenv import load_dotenv

USERS = {
    "acme-recruiter": ["recruiter", "company-acme"],
    "acme-viewer": ["viewer", "company-acme"],
    "globex-recruiter": ["recruiter", "company-globex"],
}


def cognito(command: str, **request: object) -> None:
    # A file only you can read, deleted right after the call. Passing the password as an argument
    # would show it to every program on this machine.
    with tempfile.NamedTemporaryFile("w", suffix=".json") as file:
        json.dump({"UserPoolId": os.environ["COGNITO_USER_POOL_ID"], **request}, file)
        file.flush()
        result = subprocess.run(
            ["aws", "cognito-idp", command, "--region", os.environ["COGNITO_REGION"]]
            + ["--cli-input-json", f"file://{file.name}"],
            capture_output=True,
            text=True,
        )
    if result.returncode and "UsernameExistsException" not in result.stderr:
        sys.exit(f"{command} failed: {result.stderr.strip()}")


def main() -> None:
    load_dotenv()
    print("Passwords need 12+ characters with upper and lower case, a number and a symbol.")
    for username, groups in USERS.items():
        password = getpass.getpass(f"Password for {username}: ")
        cognito("admin-create-user", Username=username, MessageAction="SUPPRESS")
        cognito("admin-set-user-password", Username=username, Password=password, Permanent=True)
        for group in groups:
            cognito("admin-add-user-to-group", Username=username, GroupName=group)
        print(f"  {username}: {', '.join(groups)}")


if __name__ == "__main__":
    main()

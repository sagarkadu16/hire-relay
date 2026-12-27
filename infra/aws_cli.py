"""Runs the AWS CLI for the scripts in this folder."""

import json
import subprocess
import sys

REGION = "ap-southeast-2"


def aws(*arguments: str) -> dict:
    result = subprocess.run(
        ["aws", *arguments, "--region", REGION, "--output", "json"], capture_output=True, text=True
    )
    if result.returncode:
        sys.exit(f"aws {' '.join(arguments[:2])} failed: {result.stderr.strip()}")
    return json.loads(result.stdout) if result.stdout.strip() else {}


def describe(stack: str) -> dict:
    return aws("cloudformation", "describe-stacks", "--stack-name", stack)["Stacks"][0]


def outputs(stack: str) -> dict[str, str]:
    return {item["OutputKey"]: item["OutputValue"] for item in describe(stack).get("Outputs", [])}

"""Release a version. Every command here changes AWS, so run it yourself or from GitHub Actions.

python3 -m infra.release push               build this commit's images and upload them
python3 -m infra.release migrate            prepare the database
python3 -m infra.release seed               replace the candidates with the sample data
python3 -m infra.release deploy             migrate, then run this commit
python3 -m infra.release rollback COMMIT    run an older commit again

Only the version changes. For changes to the infrastructure itself, use "cdk deploy".
"""

import argparse
import json
import subprocess
import sys

from infra.aws_cli import REGION, aws, describe, outputs

IMAGES = ["api", "mcp", "web", "migrate"]
MIGRATIONS, APP = "RecruitingMcpMigrations", "RecruitingMcpApp"


def run(*command: str, **options) -> str:
    result = subprocess.run(command, stdout=subprocess.PIPE, text=True, **options)
    if result.returncode:
        sys.exit(f"{' '.join(command[:2])} failed")
    return result.stdout.strip()


def current_commit() -> str:
    return run("git", "rev-parse", "HEAD")


def is_uploaded(image: str, commit: str) -> bool:
    found = aws(
        "ecr",
        "batch-get-image",
        "--repository-name",
        f"hire-relay/{image}",
        "--image-ids",
        f"imageTag={commit}",
        "--query",
        "images[].imageId",
    )
    return bool(found)


def push() -> None:
    if run("git", "status", "--porcelain"):
        sys.exit("Commit your changes first. An image is named after the commit it came from.")
    commit = current_commit()
    account = aws("sts", "get-caller-identity")["Account"]
    registry = f"{account}.dkr.ecr.{REGION}.amazonaws.com"
    password = run("aws", "ecr", "get-login-password", "--region", REGION)
    run("docker", "login", "--username", "AWS", "--password-stdin", registry, input=password)
    for image in IMAGES:
        if is_uploaded(image, commit):
            print(f"{image}: already uploaded")
            continue
        name = f"{registry}/hire-relay/{image}:{commit}"
        # arm64 matches the containers on AWS. Provenance would add a second, unnamed image.
        run(
            *("docker", "build", "--platform", "linux/arm64", "--provenance=false"),
            *("--target", image, "--tag", name, "."),
        )
        run("docker", "push", "--quiet", name)
        print(f"{image}: uploaded")
    print(f"Version: {commit}")


def set_version(stack: str, commit: str) -> None:
    """Change which commit a stack runs, and nothing else."""
    parameters = describe(stack)["Parameters"]
    if {"ParameterKey": "ImageTag", "ParameterValue": commit} in parameters:
        print(f"{stack}: already at {commit[:7]}")
        return
    print(f"{stack}: changing to {commit[:7]}, which takes a few minutes", flush=True)
    aws(
        *("cloudformation", "update-stack", "--stack-name", stack, "--use-previous-template"),
        *("--parameters", f"ParameterKey=ImageTag,ParameterValue={commit}"),
        *("--capabilities", "CAPABILITY_IAM"),
    )
    # Stops with an error if the new version did not start. CloudFormation then puts the old one
    # back by itself.
    aws("cloudformation", "wait", "stack-update-complete", "--stack-name", stack)


def run_task(*command: str) -> None:
    """Run the one-off container and wait for its result."""
    found = outputs(MIGRATIONS)
    network = {
        "awsvpcConfiguration": {
            "subnets": found["Subnets"].split(","),
            "securityGroups": [found["SecurityGroup"]],
            "assignPublicIp": "DISABLED",
        }
    }
    override = {"name": "migrate"} | ({"command": list(command)} if command else {})
    reply = aws(
        *("ecs", "run-task", "--launch-type", "FARGATE", "--cluster", found["Cluster"]),
        *("--task-definition", found["TaskDefinition"]),
        *("--network-configuration", json.dumps(network)),
        *("--overrides", json.dumps({"containerOverrides": [override]})),
    )
    if not reply["tasks"]:
        sys.exit(f"The task did not start: {reply['failures']}")
    task = ("--cluster", found["Cluster"], "--tasks", reply["tasks"][0]["taskArn"])
    print("Waiting for the database task", flush=True)
    aws("ecs", "wait", "tasks-stopped", *task)
    result = aws("ecs", "describe-tasks", *task)["tasks"][0]
    if result["containers"][0].get("exitCode") != 0:
        sys.exit(f"It failed: {result.get('stoppedReason')}. Logs: {found['LogGroup']}")
    print("Done")


def deploy() -> None:
    commit = current_commit()
    if missing := [image for image in IMAGES if not is_uploaded(image, commit)]:
        sys.exit(f"Not uploaded for {commit[:7]}: {', '.join(missing)}. Run push first.")
    set_version(MIGRATIONS, commit)
    # Before the new code starts, and while the old code still runs. So a migration must work
    # with both: add a column in one release, and remove the old one in a later release.
    run_task()
    set_version(APP, commit)
    print(outputs(APP)["AppUrl"])


def rollback(commit: str) -> None:
    commit = run("git", "rev-parse", "--verify", f"{commit}^{{commit}}")
    if missing := [i for i in IMAGES if i != "migrate" and not is_uploaded(i, commit)]:
        sys.exit(f"No image for {commit[:7]}: {', '.join(missing)}")
    # The database stays as it is. Undoing a migration could delete data.
    set_version(APP, commit)
    print(outputs(APP)["AppUrl"])


def main() -> None:
    parser = argparse.ArgumentParser(description="Release a version on AWS")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("push", "migrate", "seed", "deploy"):
        commands.add_parser(name)
    commands.add_parser("rollback").add_argument("commit")
    options = parser.parse_args()
    match options.command:
        case "push":
            push()
        case "migrate":
            run_task()
        case "seed":
            run_task("python", "-m", "api.seed")
        case "deploy":
            deploy()
        case "rollback":
            rollback(options.commit)


if __name__ == "__main__":
    main()

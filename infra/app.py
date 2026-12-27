"""CDK entry point. Run from the project root: npx aws-cdk@2 synth

Options:
  -c stage=hello          run only a demo page, to test the address before the real app
  -c github_provider=existing   this account can already sign in GitHub Actions
"""

import os

import aws_cdk as cdk

from infra.app_stack import AppStack
from infra.cognito_stack import CognitoStack
from infra.data_stack import DataStack
from infra.images_stack import ImagesStack
from infra.migrations_stack import MigrationsStack
from infra.network_stack import NetworkStack

REGION = "ap-southeast-2"


def build(app: cdk.App) -> dict[str, cdk.Stack]:
    stage = app.node.try_get_context("stage") or "app"
    if stage not in ("app", "hello"):
        raise ValueError("stage must be app or hello")
    env = cdk.Environment(account=os.environ.get("CDK_DEFAULT_ACCOUNT"), region=REGION)

    def released() -> cdk.DefaultStackSynthesizer:
        # Without this rule, GitHub's role would also need to read a setting of the CDK's own.
        return cdk.DefaultStackSynthesizer(generate_bootstrap_version_rule=False)

    cognito = CognitoStack(
        app,
        "RecruitingMcpCognito",
        env=env,
        description="Sign-in for the recruiting MCP learning project",
    )
    images = ImagesStack(
        app,
        "RecruitingMcpImages",
        env=env,
        released_stacks=["RecruitingMcpMigrations", "RecruitingMcpApp"],
        create_github_provider=app.node.try_get_context("github_provider") != "existing",
    )
    network = NetworkStack(app, "RecruitingMcpNetwork", env=env)
    data = DataStack(app, "RecruitingMcpData", env=env, network=network)
    migrations = MigrationsStack(
        app,
        "RecruitingMcpMigrations",
        env=env,
        synthesizer=released(),
        network=network,
        data=data,
        images=images,
    )
    main = AppStack(
        app,
        "RecruitingMcpApp",
        env=env,
        synthesizer=released(),
        cognito=cognito,
        network=network,
        data=data,
        images=images,
        hello=stage == "hello",
    )
    return {stack.stack_name: stack for stack in (cognito, images, network, data, migrations, main)}


if __name__ == "__main__":
    app = cdk.App()
    build(app)
    app.synth()

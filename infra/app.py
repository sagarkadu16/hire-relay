"""CDK entry point. Run from the project root: npx aws-cdk@2 synth"""

import os

import aws_cdk as cdk

from infra.cognito_stack import CognitoStack

app = cdk.App()
CognitoStack(
    app,
    "RecruitingMcpCognito",
    env=cdk.Environment(account=os.environ.get("CDK_DEFAULT_ACCOUNT"), region="ap-southeast-2"),
    description="Sign-in for the recruiting MCP learning project",
)
app.synth()

"""Where the images are stored, and the role that lets GitHub Actions release them."""

import aws_cdk as cdk
from aws_cdk import aws_ecr as ecr
from aws_cdk import aws_iam as iam
from constructs import Construct

IMAGES = ["api", "mcp", "web", "migrate"]
GITHUB_URL = "token.actions.githubusercontent.com"
# Only jobs in this repository's "production" environment. The numbers are GitHub's permanent IDs,
# so someone who takes over the name later does not match. See them with:
# gh api repos/sagarkadu16/hire-relay/actions/oidc/customization/sub
GITHUB_JOB = "repo:sagarkadu16@49630944/hire-relay@1508969664:environment:production"

MIGRATE_FAMILY = "hire-relay-migrate"
MIGRATE_ROLE_PATH = "/hire-relay-migrate/"


class ImagesStack(cdk.Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        released_stacks: list[str],
        create_github_provider: bool,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        self.repositories = {
            name: ecr.Repository(
                self,
                f"Images-{name}",
                repository_name=f"hire-relay/{name}",
                # A commit's image can never be replaced, so a rollback gets exactly the old code.
                image_tag_mutability=ecr.TagMutability.IMMUTABLE,
                image_scan_on_push=True,
                lifecycle_rules=[ecr.LifecycleRule(max_image_count=10)],
                removal_policy=cdk.RemovalPolicy.DESTROY,
                empty_on_delete=True,
            )
            for name in IMAGES
        }

        # An account can have only one of these per website.
        if create_github_provider:
            provider_arn = iam.OidcProviderNative(
                self,
                "GitHub",
                url=f"https://{GITHUB_URL}",
                client_ids=["sts.amazonaws.com"],
            ).oidc_provider_arn
        else:
            provider_arn = f"arn:aws:iam::{self.account}:oidc-provider/{GITHUB_URL}"

        # GitHub gets credentials that last an hour, so no AWS key is stored there.
        role = iam.Role(
            self,
            "GitHubRole",
            description="Lets GitHub Actions release hire-relay",
            assumed_by=iam.FederatedPrincipal(
                provider_arn,
                {
                    "StringEquals": {
                        f"{GITHUB_URL}:aud": "sts.amazonaws.com",
                        f"{GITHUB_URL}:sub": GITHUB_JOB,
                    }
                },
                "sts:AssumeRoleWithWebIdentity",
            ),
        )
        for repository in self.repositories.values():
            repository.grant_pull_push(role)
            repository.grant(role, "ecr:DescribeImages")
        role.add_to_policy(
            iam.PolicyStatement(
                # CloudFormation makes the change with the role "cdk deploy" gave the stack. That
                # role is powerful, so whoever can run this job can change a lot. That is why the
                # GitHub environment must ask for approval.
                actions=["cloudformation:UpdateStack", "cloudformation:DescribeStacks"],
                resources=[
                    f"arn:aws:cloudformation:{self.region}:{self.account}:stack/{name}/*"
                    for name in released_stacks
                ],
            )
        )
        ecs_arn = f"arn:aws:ecs:{self.region}:{self.account}"
        role.add_to_policy(
            iam.PolicyStatement(
                actions=["ecs:RunTask"], resources=[f"{ecs_arn}:task-definition/{MIGRATE_FAMILY}:*"]
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                actions=["ecs:DescribeTasks"],
                resources=[f"{ecs_arn}:task/RecruitingMcpNetwork-*"],
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                actions=["iam:PassRole"],
                resources=[f"arn:aws:iam::{self.account}:role{MIGRATE_ROLE_PATH}*"],
                conditions={"StringEquals": {"iam:PassedToService": "ecs-tasks.amazonaws.com"}},
            )
        )
        cdk.CfnOutput(self, "GitHubRoleArn", value=role.role_arn)

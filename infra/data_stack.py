"""Postgres and the secrets."""

import json

import aws_cdk as cdk
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_rds as rds
from aws_cdk import aws_secretsmanager as secretsmanager
from constructs import Construct

from infra.network_stack import NetworkStack
from infra.settings import MCP_SETTINGS, WEB_SETTINGS

DATABASE_NAME = "recruiting"


class DataStack(cdk.Stack):
    def __init__(
        self, scope: Construct, construct_id: str, *, network: NetworkStack, **kwargs
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        self.database = rds.DatabaseInstance(
            self,
            "Database",
            engine=rds.DatabaseInstanceEngine.postgres(version=rds.PostgresEngineVersion.VER_17),
            instance_type=ec2.InstanceType.of(ec2.InstanceClass.T4G, ec2.InstanceSize.MICRO),
            database_name=DATABASE_NAME,
            # Creates tables and users. No running service has this password.
            credentials=rds.Credentials.from_generated_secret("owner"),
            vpc=network.vpc,
            vpc_subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PRIVATE_ISOLATED),
            security_groups=[network.database_group],
            allocated_storage=20,
            storage_type=rds.StorageType.GP3,
            storage_encrypted=True,
            backup_retention=cdk.Duration.days(7),
            # Synthetic data only, so "cdk destroy" removes everything and leaves no snapshot to
            # pay for. With real data these three would be the opposite.
            delete_automated_backups=True,
            deletion_protection=False,
            removal_policy=cdk.RemovalPolicy.DESTROY,
        )
        self.owner_login = self.database.secret
        self.api_login = rds.DatabaseSecret(self, "ApiLogin", username="api_app")
        self.mcp_login = rds.DatabaseSecret(self, "McpLogin", username="mcp_app")
        self.web_login = rds.DatabaseSecret(self, "WebLogin", username="web_app")

        # AWS makes these up. Nobody needs to see them.
        self.service_key = self._random("ServiceKey", "Proves a caller is the MCP server")
        self.approval_key = self._random("ApprovalKey", "Signs and checks approvals")

        self.web_settings = self._to_fill_in("WebSettings", WEB_SETTINGS)
        self.mcp_settings = self._to_fill_in("McpSettings", MCP_SETTINGS)
        cdk.CfnOutput(self, "WebSettingsArn", value=self.web_settings.secret_arn)
        cdk.CfnOutput(self, "McpSettingsArn", value=self.mcp_settings.secret_arn)

    def _random(self, name: str, description: str) -> secretsmanager.Secret:
        return secretsmanager.Secret(
            self,
            name,
            description=description,
            generate_secret_string=secretsmanager.SecretStringGenerator(
                password_length=64, exclude_punctuation=True
            ),
        )

    def _to_fill_in(self, name: str, settings: list[str]) -> secretsmanager.Secret:
        """A secret with the right names and no real values, which never belong in this code."""
        return secretsmanager.Secret(
            self,
            name,
            description="Filled in by infra.set_secrets",
            generate_secret_string=secretsmanager.SecretStringGenerator(
                secret_string_template=json.dumps(dict.fromkeys(settings, "not-set")),
                generate_string_key="UNUSED",
            ),
        )

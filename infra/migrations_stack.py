"""The one-off task that prepares the database. It is defined here and started by infra.release."""

import aws_cdk as cdk
from aws_cdk import aws_ecs as ecs
from constructs import Construct

from infra.data_stack import DataStack
from infra.images_stack import MIGRATE_FAMILY, MIGRATE_ROLE_PATH, ImagesStack
from infra.network_stack import NetworkStack
from infra.tasks import add_task, database_settings, image_tag


class MigrationsStack(cdk.Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        network: NetworkStack,
        data: DataStack,
        images: ImagesStack,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        environment, secrets = database_settings(data, data.owner_login)
        for setting, login in (
            ("API_DB_PASSWORD", data.api_login),
            ("MCP_DB_PASSWORD", data.mcp_login),
            ("WEB_DB_PASSWORD", data.web_login),
        ):
            secrets[setting] = ecs.Secret.from_secrets_manager(login, "password")
        task, log_group = add_task(
            self,
            "Migrate",
            images.repositories["migrate"],
            image_tag(self),
            environment=environment,
            secrets=secrets,
            family=MIGRATE_FAMILY,
            role_path=MIGRATE_ROLE_PATH,
        )

        cdk.CfnOutput(self, "Cluster", value=network.cluster.cluster_name)
        cdk.CfnOutput(self, "TaskDefinition", value=task.task_definition_arn)
        subnets = [subnet.subnet_id for subnet in network.vpc.private_subnets]
        cdk.CfnOutput(self, "Subnets", value=cdk.Fn.join(",", subnets))
        cdk.CfnOutput(self, "SecurityGroup", value=network.migrate_group.security_group_id)
        cdk.CfnOutput(self, "LogGroup", value=log_group.log_group_name)

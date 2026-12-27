"""The three services, the public address, sign-in for that address, and alarms."""

import aws_cdk as cdk
from aws_cdk import aws_cloudfront as cloudfront
from aws_cdk import aws_cloudfront_origins as origins
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as actions
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_ecs as ecs
from aws_cdk import aws_elasticloadbalancingv2 as elb
from aws_cdk import aws_logs as logs
from aws_cdk import aws_servicediscovery as servicediscovery
from aws_cdk import aws_sns as sns
from constructs import Construct

from infra.cognito_stack import CognitoStack, add_app_client
from infra.data_stack import DataStack
from infra.images_stack import ImagesStack
from infra.network_stack import API_PORT, INTERNAL_DOMAIN, MCP_PORT, WEB_PORT, NetworkStack
from infra.settings import MCP_SETTINGS, WEB_SETTINGS
from infra.tasks import add_task, database_settings, image_tag

# The server's name in tokens and approvals, not where it is reached. Different from the local
# one, so a token from a laptop does not work here. Cognito requires https in it.
MCP_IDENTITY = f"https://mcp.{INTERNAL_DOMAIN}/mcp"

HELLO_COMMAND = ["streamlit", "hello", "--server.address=0.0.0.0", "--server.headless=true"]


class AppStack(cdk.Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        cognito: CognitoStack,
        network: NetworkStack,
        data: DataStack,
        images: ImagesStack,
        hello: bool,
        **kwargs,
    ) -> None:
        """hello: run only Streamlit's own demo page, to test the address before the real app."""
        super().__init__(scope, construct_id, **kwargs)
        self.network = network
        tag = image_tag(self)

        balancer = elb.ApplicationLoadBalancer(
            self,
            "Balancer",
            vpc=network.vpc,
            internet_facing=False,
            security_group=network.balancer_group,
            vpc_subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS),
            idle_timeout=cdk.Duration.seconds(60),
            drop_invalid_header_fields=True,
        )
        site = cloudfront.Distribution(
            self,
            "Site",
            comment="hire-relay",
            default_behavior=cloudfront.BehaviorOptions(
                # CloudFront reaches the balancer through a private connection into the network.
                origin=origins.VpcOrigin.with_application_load_balancer(
                    balancer,
                    protocol_policy=cloudfront.OriginProtocolPolicy.HTTP_ONLY,
                    read_timeout=cdk.Duration.seconds(60),
                ),
                viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                allowed_methods=cloudfront.AllowedMethods.ALLOW_ALL,
                # Pages are personal, so nothing may be cached. Streamlit also needs the cookies,
                # query strings and WebSocket headers.
                cache_policy=cloudfront.CachePolicy.CACHING_DISABLED,
                origin_request_policy=cloudfront.OriginRequestPolicy.ALL_VIEWER,
            ),
        )
        public_url = f"https://{site.distribution_domain_name}"
        client = add_app_client(self, cognito.pool, MCP_IDENTITY, public_url, name="aws")

        def settings_from(secret, names: list[str]) -> dict[str, ecs.Secret]:
            return {name: ecs.Secret.from_secrets_manager(secret, name) for name in names}

        api_environment, api_secrets = database_settings(data, data.api_login)
        api_task, api_logs = add_task(
            self,
            "Api",
            images.repositories["api"],
            tag,
            environment=api_environment,
            secrets={
                **api_secrets,
                "SERVICE_KEY": ecs.Secret.from_secrets_manager(data.service_key),
            },
            port=API_PORT,
        )

        mcp_environment, mcp_secrets = database_settings(data, data.mcp_login)
        mcp_task, mcp_logs = add_task(
            self,
            "Mcp",
            images.repositories["mcp"],
            tag,
            environment={
                **mcp_environment,
                "API_URL": f"http://api.{INTERNAL_DOMAIN}:{API_PORT}",
                "MCP_SERVER_URL": MCP_IDENTITY,
                "COGNITO_REGION": self.region,
                "COGNITO_USER_POOL_ID": cognito.pool.user_pool_id,
                "COGNITO_CLIENT_ID": client.user_pool_client_id,
            },
            secrets={
                **mcp_secrets,
                **settings_from(data.mcp_settings, MCP_SETTINGS),
                "SERVICE_KEY": ecs.Secret.from_secrets_manager(data.service_key),
                "APPROVAL_SIGNING_KEY": ecs.Secret.from_secrets_manager(data.approval_key),
            },
            port=MCP_PORT,
        )

        web_environment, web_secrets = database_settings(data, data.web_login)
        web_task, web_logs = add_task(
            self,
            "Web",
            images.repositories["web"],
            tag,
            environment={
                **web_environment,
                "PUBLIC_URL": public_url,
                "MCP_SERVER_URL": MCP_IDENTITY,
                "MCP_CONNECT_URL": f"http://mcp.{INTERNAL_DOMAIN}:{MCP_PORT}/mcp",
                "COGNITO_CLIENT_ID": client.user_pool_client_id,
                "COGNITO_DOMAIN": cognito.domain.base_url(),
            },
            secrets={
                **web_secrets,
                **settings_from(data.web_settings, WEB_SETTINGS),
                "APPROVAL_SIGNING_KEY": ecs.Secret.from_secrets_manager(data.approval_key),
            },
            cpu=512,
            memory=1024,
            port=WEB_PORT,
            health_path="/_stcore/health",
            command=HELLO_COMMAND if hello else None,
        )

        # One copy of each: sign-ins and rate limits are kept in memory.
        behind = 0 if hello else 1
        api = self._service("Api", api_task, network.api_group, behind, dns_name="api")
        mcp = self._service("Mcp", mcp_task, network.mcp_group, behind, dns_name="mcp")
        web = self._service("Web", web_task, network.web_group, 1)
        mcp.node.add_dependency(api)
        web.node.add_dependency(mcp)

        # The balancer's group already allows only CloudFront, so do not open it to everyone.
        listener = balancer.add_listener("Http", port=80, open=False)
        targets = listener.add_targets(
            "Web",
            port=WEB_PORT,
            protocol=elb.ApplicationProtocol.HTTP,
            targets=[web],
            health_check=elb.HealthCheck(path="/_stcore/health", interval=cdk.Duration.seconds(15)),
            deregistration_delay=cdk.Duration.seconds(30),
            # Two copies run for a moment during a release, and a sign-in lives in only one.
            stickiness_cookie_duration=cdk.Duration.hours(1),
        )

        cdk.CfnOutput(self, "AppUrl", value=public_url)
        if not hello:
            self._add_alarms(
                {"Api": (api, api_logs), "Mcp": (mcp, mcp_logs), "Web": (web, web_logs)}, targets
            )

    def _service(
        self,
        name: str,
        task: ecs.FargateTaskDefinition,
        group: ec2.SecurityGroup,
        copies: int,
        dns_name: str | None = None,
    ) -> ecs.FargateService:
        names = None
        if dns_name:
            names = ecs.CloudMapOptions(
                name=dns_name,
                cloud_map_namespace=self.network.namespace,
                dns_record_type=servicediscovery.DnsRecordType.A,
                dns_ttl=cdk.Duration.seconds(10),
            )
        return ecs.FargateService(
            self,
            f"{name}Service",
            cluster=self.network.cluster,
            task_definition=task,
            desired_count=copies,
            security_groups=[group],
            vpc_subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS),
            assign_public_ip=False,
            cloud_map_options=names,
            # Start the new copy before stopping the old one. If the new one keeps failing, go
            # back to the old version without waiting for a person.
            min_healthy_percent=100,
            max_healthy_percent=200,
            circuit_breaker=ecs.DeploymentCircuitBreaker(rollback=True),
        )

    def _add_alarms(
        self,
        services: dict[str, tuple[ecs.FargateService, logs.LogGroup]],
        targets: elb.ApplicationTargetGroup,
    ) -> None:
        topic = sns.Topic(self, "Alarms")
        cdk.CfnOutput(self, "AlarmTopicArn", value=topic.topic_arn)
        minute = cdk.Duration.minutes(1)

        def alarm(name: str, metric: cloudwatch.IMetric, description: str, **options) -> None:
            options = {
                "threshold": 1,
                "comparison_operator": (
                    cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD
                ),
                "evaluation_periods": 1,
                "treat_missing_data": cloudwatch.TreatMissingData.NOT_BREACHING,
                **options,
            }
            cloudwatch.Alarm(
                self, name, metric=metric, alarm_description=description, **options
            ).add_alarm_action(actions.SnsAction(topic))

        for name, (service, log_group) in services.items():
            # Each running copy reports its CPU once a minute, so the number of reports is the
            # number of copies. No report at all means nothing is running.
            alarm(
                f"{name}Down",
                service.metric_cpu_utilization(statistic="SampleCount", period=minute),
                f"No copy of {name} is running",
                comparison_operator=cloudwatch.ComparisonOperator.LESS_THAN_THRESHOLD,
                evaluation_periods=3,
                treat_missing_data=cloudwatch.TreatMissingData.BREACHING,
            )
            errors = logs.MetricFilter(
                self,
                f"{name}ErrorFilter",
                log_group=log_group,
                filter_pattern=logs.FilterPattern.any_term("ERROR", "CRITICAL", "Traceback"),
                metric_namespace="HireRelay",
                metric_name=f"{name}Errors",
            )
            alarm(
                f"{name}Errors",
                errors.metric(statistic="Sum", period=cdk.Duration.minutes(5)),
                f"{name} logged an error",
            )
        alarm(
            "WebUnhealthy",
            targets.metrics.unhealthy_host_count(statistic="Maximum", period=minute),
            "The web app is failing its health check",
            evaluation_periods=3,
        )
        alarm(
            "WebServerErrors",
            targets.metrics.http_code_target(
                elb.HttpCodeTarget.TARGET_5XX_COUNT,
                statistic="Sum",
                period=cdk.Duration.minutes(5),
            ),
            "The web app replied with a server error",
        )

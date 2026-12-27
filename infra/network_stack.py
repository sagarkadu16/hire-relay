"""The private network, and who may talk to whom inside it."""

import aws_cdk as cdk
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_ecs as ecs
from aws_cdk import aws_servicediscovery as servicediscovery
from constructs import Construct

INTERNAL_DOMAIN = "hire-relay.internal"  # exists only inside this network
WEB_PORT, MCP_PORT, API_PORT = 8765, 9000, 8000


class NetworkStack(cdk.Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        # Only the NAT gateway is in a public subnet. The containers use it to call out, for
        # example to Slack, and nothing on the internet can call in. One is enough for a demo; a
        # real product has one per zone. It costs money every hour.
        self.vpc = ec2.Vpc(
            self,
            "Vpc",
            max_azs=2,  # the load balancer and RDS both require two zones
            nat_gateways=1,
            subnet_configuration=[
                ec2.SubnetConfiguration(name="public", subnet_type=ec2.SubnetType.PUBLIC),
                ec2.SubnetConfiguration(
                    name="services", subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS
                ),
                ec2.SubnetConfiguration(
                    name="database", subnet_type=ec2.SubnetType.PRIVATE_ISOLATED
                ),
            ],
        )
        self.cluster = ecs.Cluster(self, "Cluster", vpc=self.vpc)
        self.namespace = servicediscovery.PrivateDnsNamespace(
            self, "Names", vpc=self.vpc, name=INTERNAL_DOMAIN
        )

        self.balancer_group = self._group("Balancer", "Load balancer")
        self.web_group = self._group("Web", "Web app")
        self.mcp_group = self._group("Mcp", "MCP server")
        self.api_group = self._group("Api", "Recruiting API")
        self.migrate_group = self._group("Migrate", "One-off database tasks")
        self.database_group = self._group("Database", "Postgres")

        # Each arrow allows one direction on one port. Everything else is blocked.
        cloudfront = ec2.PrefixList.from_lookup(
            self,
            "CloudFront",
            prefix_list_name="com.amazonaws.global.cloudfront.origin-facing",
        )
        self.balancer_group.add_ingress_rule(
            ec2.Peer.prefix_list(cloudfront.prefix_list_id), ec2.Port.tcp(80), "CloudFront"
        )
        self._allow(self.balancer_group, self.web_group, WEB_PORT)
        self._allow(self.web_group, self.mcp_group, MCP_PORT)
        self._allow(self.mcp_group, self.api_group, API_PORT)
        for group in (self.web_group, self.mcp_group, self.api_group, self.migrate_group):
            self._allow(group, self.database_group, 5432)
            # Every task downloads its image and secrets, and sends its logs, over HTTPS.
            group.add_egress_rule(ec2.Peer.any_ipv4(), ec2.Port.tcp(443), "HTTPS")

    def _group(self, name: str, description: str) -> ec2.SecurityGroup:
        return ec2.SecurityGroup(
            self, name, vpc=self.vpc, description=description, allow_all_outbound=False
        )

    @staticmethod
    def _allow(source: ec2.SecurityGroup, target: ec2.SecurityGroup, port: int) -> None:
        source.add_egress_rule(target, ec2.Port.tcp(port))
        target.add_ingress_rule(source, ec2.Port.tcp(port))

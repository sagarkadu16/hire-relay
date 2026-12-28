"""The rules the AWS setup must keep, checked on the templates. Nothing here contacts AWS.

Needs the CDK: uv run --group infra pytest tests/test_infra.py
"""

import json
from pathlib import Path

import pytest

cdk = pytest.importorskip("aws_cdk", reason="needs --group infra")

from infra.app import build  # noqa: E402

SERVICES = ("api", "mcp", "web")


def templates(stage: str) -> dict[str, dict]:
    app = cdk.App(context={"stage": stage})
    stacks = build(app)
    assembly = app.synth()
    return {name: assembly.get_stack_by_name(name).template for name in stacks}


@pytest.fixture(scope="module")
def aws():
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("CDK_DEFAULT_ACCOUNT", "111111111111")
        yield templates("app")


def of_type(template: dict, kind: str) -> dict[str, dict]:
    return {k: v["Properties"] for k, v in template["Resources"].items() if v["Type"] == kind}


def containers(template: dict) -> dict[str, dict]:
    tasks = of_type(template, "AWS::ECS::TaskDefinition").values()
    return {task["ContainerDefinitions"][0]["Name"]: task for task in tasks}


def test_only_cloudfront_can_reach_the_app_from_outside(aws):
    network = aws["RecruitingMcpNetwork"]
    groups = of_type(network, "AWS::EC2::SecurityGroup")
    rules = list(of_type(network, "AWS::EC2::SecurityGroupIngress").values())
    rules += [rule for group in groups.values() for rule in group.get("SecurityGroupIngress", [])]
    from_outside = [rule for rule in rules if "SourceSecurityGroupId" not in rule]
    assert [(rule["FromPort"], "SourcePrefixListId" in rule) for rule in from_outside] == [
        (80, True)
    ]

    app = aws["RecruitingMcpApp"]
    assert not of_type(app, "AWS::EC2::SecurityGroupIngress")
    [balancer] = of_type(app, "AWS::ElasticLoadBalancingV2::LoadBalancer").values()
    assert balancer["Scheme"] == "internal"
    for service in of_type(app, "AWS::ECS::Service").values():
        settings = service["NetworkConfiguration"]["AwsvpcConfiguration"]
        assert settings["AssignPublicIp"] == "DISABLED"


def test_each_service_accepts_only_its_caller(aws):
    def name(reference: dict) -> str:
        return reference["Fn::GetAtt"][0][:-8]  # without the CDK's random ending

    rules = of_type(aws["RecruitingMcpNetwork"], "AWS::EC2::SecurityGroupIngress").values()
    allowed = {
        (name(rule["SourceSecurityGroupId"]), name(rule["GroupId"]), rule["FromPort"])
        for rule in rules
        if "SourceSecurityGroupId" in rule
    }
    assert allowed == {
        ("Balancer", "Web", 8765),
        ("Web", "Mcp", 9000),
        ("Mcp", "Api", 8000),
        ("Web", "Database", 5432),
        ("Mcp", "Database", 5432),
        ("Api", "Database", 5432),
        ("Migrate", "Database", 5432),
    }


def test_the_database_is_private_encrypted_and_leaves_nothing_behind(aws):
    resources = aws["RecruitingMcpData"]["Resources"].values()
    [database] = [r for r in resources if r["Type"] == "AWS::RDS::DBInstance"]
    settings = database["Properties"]
    assert settings["PubliclyAccessible"] is False
    assert settings["StorageEncrypted"] is True
    assert settings["BackupRetentionPeriod"] == 7
    assert settings["DeleteAutomatedBackups"] is True
    assert database["DeletionPolicy"] == database["UpdateReplacePolicy"] == "Delete"


def test_each_service_gets_only_its_own_secrets(aws):
    app = containers(aws["RecruitingMcpApp"])
    names = {
        service: {secret["Name"] for secret in app[service]["ContainerDefinitions"][0]["Secrets"]}
        for service in SERVICES
    }
    login = {"POSTGRES_USER", "POSTGRES_PASSWORD"}
    traces = {"LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_BASE_URL"}
    assert names["api"] == login | {"SERVICE_KEY"}
    assert names["mcp"] == login | traces | {
        "SERVICE_KEY",
        "APPROVAL_SIGNING_KEY",
        "SLACK_WEBHOOK_URL",
        "GOOGLE_SERVICE_ACCOUNT_JSON",
        "TRACKING_SHEET_ID",
    }
    assert names["web"] == login | traces | {
        "APPROVAL_SIGNING_KEY",
        "OPENROUTER_API_KEY",
        "OPENROUTER_MODEL",
    }


def test_aws_never_traces_content(aws):
    for stack in ("RecruitingMcpApp", "RecruitingMcpMigrations"):
        assert "TRACE_CONTENT" not in json.dumps(aws[stack])


def test_no_secret_is_a_plain_setting(aws):
    for stack in ("RecruitingMcpApp", "RecruitingMcpMigrations"):
        for task in containers(aws[stack]).values():
            [container] = task["ContainerDefinitions"]
            plain = {setting["Name"] for setting in container["Environment"]}
            assert not plain & {secret["Name"] for secret in container["Secrets"]}
            assert not [n for n in plain if n.endswith(("_KEY", "PASSWORD", "WEBHOOK_URL"))]


def test_the_services_code_has_no_aws_permissions(aws):
    template = aws["RecruitingMcpApp"]
    policies = of_type(template, "AWS::IAM::Policy").values()
    with_permissions = {role["Ref"] for policy in policies for role in policy["Roles"]}
    tasks = of_type(template, "AWS::ECS::TaskDefinition").values()
    used_by_code = {task["TaskRoleArn"]["Fn::GetAtt"][0] for task in tasks}
    assert len(used_by_code) == 3  # one role each
    assert not used_by_code & with_permissions
    assert not [r for r in of_type(template, "AWS::IAM::Role").values() if "ManagedPolicyArns" in r]


def test_pages_are_never_cached_and_use_https(aws):
    [site] = of_type(aws["RecruitingMcpApp"], "AWS::CloudFront::Distribution").values()
    behavior = site["DistributionConfig"]["DefaultCacheBehavior"]
    assert behavior["ViewerProtocolPolicy"] == "redirect-to-https"
    # AWS's fixed IDs for the policies CachingDisabled and AllViewer.
    assert behavior["CachePolicyId"] == "4135ea2d-6df8-44a3-9df3-4b5a84be39ad"
    assert behavior["OriginRequestPolicyId"] == "216adef6-5c7f-47e4-b989-5492eafa07d3"


def test_the_public_app_has_its_own_sign_in(aws):
    [client] = of_type(aws["RecruitingMcpApp"], "AWS::Cognito::UserPoolClient").values()
    assert "localhost" not in json.dumps(client)
    [server] = of_type(aws["RecruitingMcpApp"], "AWS::Cognito::UserPoolResourceServer").values()
    for service in ("mcp", "web"):
        [container] = containers(aws["RecruitingMcpApp"])[service]["ContainerDefinitions"]
        settings = {s["Name"]: s["Value"] for s in container["Environment"]}
        assert settings["MCP_SERVER_URL"] == server["Identifier"]


def test_github_can_only_release(aws):
    images = aws["RecruitingMcpImages"]
    [role] = of_type(images, "AWS::IAM::Role").values()
    [trust] = role["AssumeRolePolicyDocument"]["Statement"]
    assert trust["Condition"] == {
        "StringEquals": {
            "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
            "token.actions.githubusercontent.com:sub": (
                "repo:sagarkadu16@49630944/hire-relay@1508969664:environment:production"
            ),
        }
    }
    [policy] = of_type(images, "AWS::IAM::Policy").values()
    for statement in policy["PolicyDocument"]["Statement"]:
        if statement["Resource"] == "*":
            assert statement["Action"] == "ecr:GetAuthorizationToken"


def test_a_release_changes_one_setting(aws):
    """infra/release.py sends only ImageTag, so another setting would break it."""
    for stack in ("RecruitingMcpApp", "RecruitingMcpMigrations"):
        assert list(aws[stack]["Parameters"]) == ["ImageTag"]


def test_hello_runs_only_the_demo_page(monkeypatch):
    monkeypatch.setenv("CDK_DEFAULT_ACCOUNT", "111111111111")
    template = templates("hello")["RecruitingMcpApp"]
    services = of_type(template, "AWS::ECS::Service")
    copies = {name[:3]: service["DesiredCount"] for name, service in services.items()}
    assert copies == {"Api": 0, "Mcp": 0, "Web": 1}
    [web] = containers(template)["web"]["ContainerDefinitions"]
    assert web["Command"][:2] == ["streamlit", "hello"]


def test_every_secret_the_apps_read_can_be_filled_in():
    """The names in infra/settings.py must also be settings that the code really uses."""
    from infra.settings import MCP_SETTINGS, WEB_SETTINGS

    root = Path(__file__).parents[1]
    code = "".join(
        path.read_text()
        for folder in ("agent", "mcp_server", "shared")
        for path in (root / folder).glob("*.py")
    )
    assert not [name for name in {*WEB_SETTINGS, *MCP_SETTINGS} if name not in code]

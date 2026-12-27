"""What every container on AWS has in common."""

import aws_cdk as cdk
from aws_cdk import aws_ecr as ecr
from aws_cdk import aws_ecs as ecs
from aws_cdk import aws_iam as iam
from aws_cdk import aws_logs as logs
from aws_cdk import aws_secretsmanager as secretsmanager

from infra.data_stack import DATABASE_NAME, DataStack


def image_tag(stack: cdk.Stack) -> str:
    """Which commit to run. A release changes only this value."""
    parameter = cdk.CfnParameter(
        stack,
        "ImageTag",
        allowed_pattern="[0-9a-f]{40}",
        constraint_description="must be a full commit ID",
    )
    return parameter.value_as_string


def database_settings(
    data: DataStack, login: secretsmanager.ISecret
) -> tuple[dict[str, str], dict[str, ecs.Secret]]:
    settings = {
        "POSTGRES_HOST": data.database.db_instance_endpoint_address,
        "POSTGRES_PORT": data.database.db_instance_endpoint_port,
        "POSTGRES_DB": DATABASE_NAME,
        "PGSSLMODE": "require",  # never fall back to an unencrypted connection
    }
    secrets = {
        "POSTGRES_USER": ecs.Secret.from_secrets_manager(login, "username"),
        "POSTGRES_PASSWORD": ecs.Secret.from_secrets_manager(login, "password"),
    }
    return settings, secrets


def add_task(
    stack: cdk.Stack,
    name: str,
    repository: ecr.IRepository,
    tag: str,
    *,
    environment: dict[str, str],
    secrets: dict[str, ecs.Secret],
    cpu: int = 256,
    memory: int = 512,
    port: int | None = None,
    health_path: str = "/health",
    command: list[str] | None = None,
    family: str | None = None,
    role_path: str | None = None,
) -> tuple[ecs.FargateTaskDefinition, logs.LogGroup]:
    # Two roles per service. AWS uses the first to start the container: get its image, its own
    # secrets and write its logs. The code runs as the second, which can do nothing on AWS.
    ecs_tasks = iam.ServicePrincipal("ecs-tasks.amazonaws.com")
    start_role = iam.Role(stack, f"{name}StartRole", assumed_by=ecs_tasks, path=role_path)
    code_role = iam.Role(stack, f"{name}CodeRole", assumed_by=ecs_tasks, path=role_path)

    log_group = logs.LogGroup(
        stack,
        f"{name}Logs",
        retention=logs.RetentionDays.ONE_WEEK,
        removal_policy=cdk.RemovalPolicy.DESTROY,
    )
    task = ecs.FargateTaskDefinition(
        stack,
        f"{name}Task",
        family=family,
        cpu=cpu,
        memory_limit_mib=memory,
        execution_role=start_role,
        task_role=code_role,
        runtime_platform=ecs.RuntimePlatform(
            cpu_architecture=ecs.CpuArchitecture.ARM64,  # cheaper than Intel
            operating_system_family=ecs.OperatingSystemFamily.LINUX,
        ),
    )
    linux = ecs.LinuxParameters(stack, f"{name}Linux", init_process_enabled=True)
    linux.drop_capabilities(ecs.Capability.ALL)
    health_check = None
    if port:  # Fargate ignores the health check in the Dockerfile
        address = f"http://127.0.0.1:{port}{health_path}"
        health_check = ecs.HealthCheck(
            command=[
                "CMD",
                "python",
                "-c",
                f"import urllib.request as u; u.urlopen('{address}', timeout=3)",
            ],
            interval=cdk.Duration.seconds(10),
            timeout=cdk.Duration.seconds(5),
            start_period=cdk.Duration.seconds(60),
        )
    task.add_container(
        name.lower(),
        image=ecs.ContainerImage.from_ecr_repository(repository, tag),
        command=command,
        environment=environment,
        secrets=secrets,
        port_mappings=[ecs.PortMapping(container_port=port)] if port else None,
        health_check=health_check,
        linux_parameters=linux,
        logging=ecs.LogDriver.aws_logs(stream_prefix=name.lower(), log_group=log_group),
    )
    return task, log_group

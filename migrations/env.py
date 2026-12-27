"""Alembic entry point. The database URL comes from .env, never from alembic.ini."""

from logging.config import fileConfig

from alembic import context

from agent.db import Base as AgentBase
from api.db import database_url, engine
from api.models import Base as ApiBase
from mcp_server.db import Base as McpServerBase

if context.config.config_file_name is not None:
    fileConfig(context.config.config_file_name)

# One migration history covers every service's tables.
target_metadata = [ApiBase.metadata, McpServerBase.metadata, AgentBase.metadata]


def include_name(name: str | None, type_: str, parent_names: dict) -> bool:
    """Skip LangGraph's tables. It creates them itself, and Alembic would try to drop them."""
    return not (type_ == "table" and name is not None and name.startswith("checkpoint"))


def run_migrations_offline() -> None:
    """Print the SQL instead of running it (alembic upgrade head --sql)."""
    context.configure(
        url=database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        include_name=include_name,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    with engine.connect() as connection:
        context.configure(
            connection=connection, target_metadata=target_metadata, include_name=include_name
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

"""Alembic entry point. The database URL comes from .env, never from alembic.ini."""

from logging.config import fileConfig

from alembic import context

from api.db import database_url, engine
from api.models import Base as ApiBase
from mcp_server.db import Base as McpServerBase

if context.config.config_file_name is not None:
    fileConfig(context.config.config_file_name)

# One migration history covers both services' tables.
target_metadata = [ApiBase.metadata, McpServerBase.metadata]


def run_migrations_offline() -> None:
    """Print the SQL instead of running it (alembic upgrade head --sql)."""
    context.configure(url=database_url(), target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

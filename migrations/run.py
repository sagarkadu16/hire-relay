"""Prepare the database: uv run python migrations/run.py

Run this once before starting the services, and again after updating the code. It is separate from
the services so that two copies of one cannot create the same tables at the same moment.
"""

import asyncio

from alembic import command
from alembic.config import Config

from agent.conversations import saved_state
from migrations.users import create_service_users


async def create_conversation_tables() -> None:
    """LangGraph manages the tables that hold messages."""
    async with saved_state() as checkpointer:
        await checkpointer.setup()


if __name__ == "__main__":
    command.upgrade(Config("alembic.ini"), "head")
    asyncio.run(create_conversation_tables())
    create_service_users()
    print("The database is ready.")

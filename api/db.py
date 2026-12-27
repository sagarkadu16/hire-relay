"""Database connection settings, shared by the API and the migrations."""

import os
from collections.abc import Iterator

from dotenv import load_dotenv
from sqlalchemy import URL, create_engine
from sqlalchemy.orm import Session, sessionmaker

load_dotenv()


def database_url() -> URL:
    # URL.create escapes special characters in the password, which an f-string would not.
    return URL.create(
        "postgresql+psycopg",
        username=os.environ["POSTGRES_USER"],
        password=os.environ["POSTGRES_PASSWORD"],
        host=os.environ.get("POSTGRES_HOST", "127.0.0.1"),
        port=int(os.environ.get("POSTGRES_PORT", "5432")),
        database=os.environ["POSTGRES_DB"],
    )


# pool_pre_ping replaces connections that died, for example after a Postgres restart.
# hide_parameters keeps values out of database error messages, which get logged.
engine = create_engine(database_url(), pool_pre_ping=True, hide_parameters=True)
SessionLocal = sessionmaker(engine)


def get_session() -> Iterator[Session]:
    """FastAPI dependency: one session per request, always closed."""
    with SessionLocal() as session:
        yield session

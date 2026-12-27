"""One database user per service, so a break-in at one service cannot reach the others' data.

Used on AWS, where the passwords are set. Locally, every service shares the user from .env.
"""

import os

from psycopg import sql
from sqlalchemy import Connection

from api.db import engine

# user: (setting that holds its password, what it may do). Nobody may change tables or delete rows.
USERS = {
    "api_app": ("API_DB_PASSWORD", ["SELECT ON candidates, templates"]),
    "mcp_app": (
        "MCP_DB_PASSWORD",
        [
            "SELECT, INSERT, UPDATE ON outbox",
            # It can add to the audit log, but cannot read or change what is already there. The two
            # columns are the ones Postgres fills in and SQLAlchemy asks for after an insert.
            "INSERT, SELECT (id, created_at) ON audit_log",
            "USAGE ON SEQUENCE outbox_id_seq, audit_log_id_seq",
        ],
    ),
    "web_app": (
        "WEB_DB_PASSWORD",
        [
            "SELECT, INSERT ON conversations",
            "SELECT, INSERT, UPDATE ON checkpoints, checkpoint_blobs, checkpoint_writes",
        ],
    ),
}


def _create(connection: Connection, name: str, password: str, grants: list[str]) -> None:
    cursor = connection.connection.cursor()
    user = sql.Identifier(name)
    if not cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [name]).fetchone():
        cursor.execute(sql.SQL("CREATE ROLE {}").format(user))
    cursor.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(user, sql.Literal(password)))
    # Start from nothing, so a permission removed from the list above is really taken away.
    for kind in ("TABLES", "SEQUENCES"):
        cursor.execute(
            sql.SQL("REVOKE ALL ON ALL {} IN SCHEMA public FROM {}").format(sql.SQL(kind), user)
        )
    for grant in grants:
        cursor.execute(sql.SQL("GRANT {} TO {}").format(sql.SQL(grant), user))


def create_service_users() -> None:
    passwords = {name: os.environ.get(setting) for name, (setting, _) in USERS.items()}
    if not any(passwords.values()):
        return
    if missing := [name for name, password in passwords.items() if not password]:
        raise RuntimeError(f"No password set for: {', '.join(missing)}")
    with engine.begin() as connection:  # all of them or none
        for name, (_, grants) in USERS.items():
            _create(connection, name, passwords[name], grants)

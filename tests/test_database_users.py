"""Each service's database user can do its job and nothing else."""

import os
import subprocess
import sys

import psycopg
import pytest
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.errors import InsufficientPrivilege
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from agent.db import Conversation
from mcp_server.db import AuditEntry, OutboxEntry, WriteStatus, engine
from migrations.users import USERS

DATABASE = "recruiting_users_test"
PASSWORD = "p'a%ss\"word"  # characters that would break a badly built command


@pytest.fixture(scope="module")
def as_user():
    owner = engine.url.set(drivername="postgresql")

    def connect(url, **options) -> psycopg.Connection:
        return psycopg.connect(url.render_as_string(hide_password=False), **options)

    admin = connect(owner.set(database="postgres"), autocommit=True)
    existing = admin.execute(
        "SELECT rolname FROM pg_roles WHERE rolname = ANY(%s)", [list(USERS)]
    ).fetchall()
    if existing:
        pytest.skip(f"this Postgres already has {existing}, which the test would change")
    admin.execute(f"DROP DATABASE IF EXISTS {DATABASE} WITH (FORCE)")
    admin.execute(f"CREATE DATABASE {DATABASE}")
    try:
        environment = os.environ | {setting: PASSWORD for setting, _ in USERS.values()}
        environment["POSTGRES_DB"] = DATABASE
        for _ in range(2):  # every release runs it again
            subprocess.run([sys.executable, "migrations/run.py"], check=True, env=environment)
        yield lambda name: owner.set(username=name, password=PASSWORD, database=DATABASE)
    finally:
        admin.execute(f"DROP DATABASE {DATABASE} WITH (FORCE)")
        for name in USERS:
            admin.execute(f"DROP ROLE IF EXISTS {name}")
        admin.close()


def refused(url, statement: str) -> bool:
    with psycopg.connect(url.render_as_string(hide_password=False)) as connection:
        try:
            connection.execute(statement)
        except InsufficientPrivilege:
            connection.rollback()
            return True
        connection.rollback()
        return False


def session_for(url) -> Session:
    return Session(create_engine(url.set(drivername="postgresql+psycopg")))


def test_the_api_can_only_read_recruiting_data(as_user):
    url = as_user("api_app")
    assert not refused(url, "SELECT * FROM candidates, templates")
    assert refused(url, "UPDATE candidates SET name = 'x'")
    assert refused(url, "SELECT * FROM outbox")
    assert refused(url, "SELECT * FROM checkpoints")
    assert refused(url, "CREATE TABLE extra (id int)")


def test_the_mcp_server_can_write_but_not_edit_its_audit_log(as_user):
    url = as_user("mcp_app")
    with session_for(url) as session:
        entry = OutboxEntry(
            company_id="acme",
            idempotency_key="key",
            tool="send_slack_message",
            arguments_hash="hash",
            status=WriteStatus.PENDING,
        )
        session.add(entry)
        session.add(
            AuditEntry(
                company_id="acme",
                user_id="user",
                tool="send_slack_message",
                summary="1 message",
                idempotency_key="key",
                result="approved",
            )
        )
        session.commit()
        entry.status = WriteStatus.SENT
        session.commit()
    assert refused(url, "UPDATE audit_log SET result = 'x'")
    assert refused(url, "DELETE FROM audit_log")
    assert refused(url, "SELECT summary FROM audit_log")
    assert refused(url, "DELETE FROM outbox")
    assert refused(url, "SELECT * FROM candidates")


def test_the_web_app_can_save_conversations_and_nothing_else(as_user):
    url = as_user("web_app")
    with session_for(url) as session:
        session.add(Conversation(id="1", user_id="user", title="Hello"))
        session.commit()
    config = {"configurable": {"thread_id": "1", "checkpoint_ns": ""}}
    with PostgresSaver.from_conn_string(url.render_as_string(hide_password=False)) as saver:
        saved = saver.put(config, empty_checkpoint(), {}, {})
        saver.put_writes(saved, [("messages", "hi")], "task")
        assert saver.get_tuple(saved).pending_writes == [("task", "messages", "hi")]
    assert refused(url, "SELECT * FROM candidates")
    assert refused(url, "SELECT * FROM outbox")
    assert refused(url, "INSERT INTO audit_log (tool) VALUES ('x')")

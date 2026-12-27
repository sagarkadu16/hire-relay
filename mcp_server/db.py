"""The MCP server's own tables. The API's tables stay behind the API."""

import os
from datetime import datetime
from enum import StrEnum

from dotenv import load_dotenv
from sqlalchemy import (
    URL,
    DateTime,
    Enum,
    MetaData,
    String,
    UniqueConstraint,
    create_engine,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

load_dotenv()

# Repeated from the API on purpose: the two services deploy separately, and each will get its
# own database user in Phase 11.
engine = create_engine(
    URL.create(
        "postgresql+psycopg",
        username=os.environ["POSTGRES_USER"],
        password=os.environ["POSTGRES_PASSWORD"],
        host=os.environ.get("POSTGRES_HOST", "127.0.0.1"),
        port=int(os.environ.get("POSTGRES_PORT", "5432")),
        database=os.environ["POSTGRES_DB"],
    ),
    pool_pre_ping=True,
    hide_parameters=True,  # keep values out of database error messages, which get logged
)
SessionLocal = sessionmaker(engine)


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


class WriteStatus(StrEnum):
    PENDING = "pending"  # started; if it stays like this, we crashed and do not know the result
    SENT = "sent"
    UNKNOWN = "unknown"  # the other service may or may not have done it
    FAILED = "failed"  # the other service definitely did not do it


class OutboxEntry(Base):
    """One approved write. The message itself is not stored, only a hash of it."""

    __tablename__ = "outbox"

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[str] = mapped_column(String(50))
    idempotency_key: Mapped[str] = mapped_column(String(100))
    tool: Mapped[str] = mapped_column(String(100))
    arguments_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[WriteStatus] = mapped_column(
        Enum(
            WriteStatus,
            name="valid_status",
            native_enum=False,
            create_constraint=True,
            length=20,
            values_callable=lambda statuses: [s.value for s in statuses],
        )
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    # The database, not our code, decides which of two simultaneous requests came first.
    __table_args__ = (UniqueConstraint("company_id", "idempotency_key"),)


class AuditEntry(Base):
    """One event in the life of a write. See mcp_server/audit.py."""

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    company_id: Mapped[str] = mapped_column(String(50))
    user_id: Mapped[str] = mapped_column(String(100))
    tool: Mapped[str] = mapped_column(String(100))
    summary: Mapped[str] = mapped_column(String(300))
    idempotency_key: Mapped[str] = mapped_column(String(100))
    approved_by: Mapped[str | None] = mapped_column(String(100))
    result: Mapped[str] = mapped_column(String(20))
    trace_id: Mapped[str | None] = mapped_column(String(32))

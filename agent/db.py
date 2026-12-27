"""Saved conversations: who owns each one. LangGraph saves the messages in its own tables."""

import os
import uuid
from datetime import datetime

from dotenv import load_dotenv
from sqlalchemy import URL, DateTime, Index, MetaData, String, create_engine, func, select
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

load_dotenv()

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
SessionLocal = sessionmaker(engine, expire_on_commit=False)

TITLE_LENGTH = 60


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_N_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


class Conversation(Base):
    __tablename__ = "conversations"

    # Also LangGraph's thread_id, which is how the two sets of tables connect.
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(100))
    title: Mapped[str] = mapped_column(String(TITLE_LENGTH))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index(None, "user_id", "created_at"),)


class ConversationNotFound(Exception):
    """It does not exist, or it belongs to someone else. We never say which."""


def create_conversation(user_id: str, first_question: str) -> str:
    title = " ".join(first_question.split())[:TITLE_LENGTH]
    conversation = Conversation(id=str(uuid.uuid4()), user_id=user_id, title=title)
    with SessionLocal.begin() as session:
        session.add(conversation)
    return conversation.id


def list_conversations(user_id: str) -> list[Conversation]:
    query = (
        select(Conversation)
        .where(Conversation.user_id == user_id)
        .order_by(Conversation.created_at.desc())
        .limit(30)
    )
    with SessionLocal() as session:
        return list(session.scalars(query))


def check_owner(conversation_id: str, user_id: str) -> None:
    query = select(Conversation.id).where(
        Conversation.id == conversation_id, Conversation.user_id == user_id
    )
    with SessionLocal() as session:
        if session.scalar(query) is None:
            raise ConversationNotFound

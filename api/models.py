"""Database tables. Every row belongs to one company."""

from datetime import date
from enum import StrEnum

from sqlalchemy import CheckConstraint, Enum, Index, MetaData, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    # Predictable constraint names, so later migrations can change or drop them.
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


class CandidateStatus(StrEnum):
    NEW = "new"
    SCREENING = "screening"
    INTERVIEWING = "interviewing"
    PLACED = "placed"
    REJECTED = "rejected"


class Candidate(Base):
    __tablename__ = "candidates"

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[str] = mapped_column(String(50))
    name: Mapped[str] = mapped_column(String(200))
    # Stored as text plus a check constraint, which is easier to change than a Postgres enum.
    status: Mapped[CandidateStatus] = mapped_column(
        Enum(
            CandidateStatus,
            name="valid_status",
            native_enum=False,
            create_constraint=True,
            length=20,
            values_callable=lambda statuses: [s.value for s in statuses],
        )
    )
    job_title: Mapped[str] = mapped_column(String(200))
    placed_date: Mapped[date | None]
    notes: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        # A candidate has a placed date exactly when their status is "placed".
        CheckConstraint(
            "(status = 'placed') = (placed_date IS NOT NULL)", name="placed_date_matches_status"
        ),
        # company_id comes first because every query filters by it.
        Index(None, "company_id", "status"),
        Index(None, "company_id", "placed_date"),
    )


class Template(Base):
    __tablename__ = "templates"

    id: Mapped[int] = mapped_column(primary_key=True)
    company_id: Mapped[str] = mapped_column(String(50), index=True)
    name: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)

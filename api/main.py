"""Recruiting API. Only the MCP server calls it.

Run: uv run uvicorn api.main:app --reload
"""

from collections.abc import Sequence
from datetime import date, timedelta
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Path, Query
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from api.auth import CompanyId
from api.db import get_session
from api.models import Candidate, CandidateStatus, Template
from api.schemas import CandidateDetail, CandidateSummary, TemplateOut

app = FastAPI(title="Recruiting API")

DbSession = Annotated[Session, Depends(get_session)]
Limit = Annotated[int, Query(ge=1, le=20)]
MAX_INT = 2_147_483_647  # the largest value a Postgres integer column can hold


@app.get("/health", include_in_schema=False)
def health() -> dict[str, str]:
    """For Docker and the load balancer. It says nothing about the data, so it needs no key."""
    return {"status": "ok"}


@app.get("/candidates", response_model=list[CandidateSummary])
def list_candidates(
    company_id: CompanyId,
    session: DbSession,
    status: CandidateStatus | None = None,
    placed_within_days: Annotated[int | None, Query(ge=0, le=3650)] = None,
    limit: Limit = 20,
) -> Sequence[Candidate]:
    query = select(Candidate).where(Candidate.company_id == company_id)
    if status is not None:
        query = query.where(Candidate.status == status)
    if placed_within_days is not None:
        earliest = date.today() - timedelta(days=placed_within_days)
        query = query.where(Candidate.placed_date >= earliest)
    query = query.order_by(Candidate.placed_date.desc().nulls_last(), Candidate.id).limit(limit)
    return session.scalars(query).all()


@app.get("/candidates/{candidate_id}", response_model=CandidateDetail)
def get_candidate(
    candidate_id: Annotated[int, Path(ge=1, le=MAX_INT)],
    company_id: CompanyId,
    session: DbSession,
) -> Candidate:
    # Filter by company in the query itself, so another company's row is simply "not found".
    candidate = session.scalar(
        select(Candidate).where(Candidate.id == candidate_id, Candidate.company_id == company_id)
    )
    if candidate is None:
        raise HTTPException(404, "Candidate not found")
    return candidate


@app.get("/templates", response_model=list[TemplateOut])
def list_templates(
    company_id: CompanyId,
    session: DbSession,
    query: Annotated[str | None, Query(max_length=100)] = None,
    limit: Limit = 20,
) -> Sequence[Template]:
    statement = select(Template).where(Template.company_id == company_id)
    if query:
        # autoescape makes % and _ match literally instead of acting as wildcards.
        statement = statement.where(
            or_(
                Template.name.icontains(query, autoescape=True),
                Template.body.icontains(query, autoescape=True),
            )
        )
    return session.scalars(statement.order_by(Template.id).limit(limit)).all()

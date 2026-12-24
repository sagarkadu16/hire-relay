"""What leaves the API. Fields not listed here are never returned."""

from datetime import date

from pydantic import BaseModel, ConfigDict

from api.models import CandidateStatus


class CandidateSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    status: CandidateStatus
    job_title: str
    placed_date: date | None


class CandidateDetail(CandidateSummary):
    notes: str | None


class TemplateOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    body: str

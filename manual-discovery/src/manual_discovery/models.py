"""The small public interface: a vehicle request, a budget, and observed candidates."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class DiscoveryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    make: str = Field(min_length=1, max_length=100)
    model: str = Field(min_length=1, max_length=100)
    year: int = Field(ge=1900, le=2100)
    market: str = Field(default="", max_length=100)
    engine: str = Field(default="", max_length=150)
    notes: str = Field(default="", max_length=2000)


class RunBudget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_steps: int = Field(default=160, ge=1, le=300)
    max_model_calls: int = Field(default=200, ge=1, le=400)
    max_searches: int = Field(default=60, ge=1, le=200)
    max_pages: int = Field(default=120, ge=1, le=400)
    max_seconds: float = Field(default=1800, ge=1, le=7200)
    request_timeout_seconds: float = Field(default=120, ge=1, le=180)
    max_candidates: int | None = Field(default=None, ge=1, le=1000)
    max_output_tokens: int = Field(default=4096, ge=256, le=16384)


class SearchPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min_searches: int = Field(default=8, ge=1, le=100)
    patience: int = Field(default=4, ge=1, le=50)


class SearchOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, str_to_lower=True)

    results_per_search: int = Field(default=10, ge=1, le=10)
    max_result_pages: int = Field(default=3, ge=1, le=10)
    country: str | None = Field(default=None, pattern=r"^[a-z]{2}$")
    language: str | None = Field(default=None, pattern=r"^[a-z]{2}$")


class CandidateSource(BaseModel):
    source_url: str
    source_trail: list[str]
    evidence: str


class SourceLink(BaseModel):
    source_url: str
    target_url: str
    evidence: str


class Candidate(BaseModel):
    url: str
    title: str
    format: Literal["pdf", "archive", "html", "unknown"]
    source_url: str
    source_trail: list[str]
    sources: list[CandidateSource] = Field(default_factory=list)
    evidence: str
    relevance_reason: str
    access_status: Literal["linked_not_fetched", "page_read", "blocked", "error"]
    validation_status: Literal["not_validated"] = "not_validated"
    applicability_status: Literal["unverified", "potential_conflict"] = "unverified"
    applicability_warnings: list[str] = Field(default_factory=list)


class ProvisionalLead(BaseModel):
    """Observed research material, not an assessed or validated manual candidate."""

    url: str
    title: str
    source_url: str
    source_trail: list[str]
    sources: list[CandidateSource] = Field(default_factory=list)
    evidence: str
    access_status: Literal["linked_not_fetched", "page_read", "blocked", "error"]
    validation_status: Literal["not_validated"] = "not_validated"
    unresolved_reason: str


class DiscoveryResult(BaseModel):
    schema_version: int = 2
    run_id: str
    mode: Literal["live", "offline_fixture"]
    status: Literal["completed", "budget_exhausted", "failed", "interrupted"]
    request: DiscoveryRequest
    candidates: list[Candidate]
    provisional_leads: list[ProvisionalLead] = Field(default_factory=list)
    agent_summary: str
    stop_reason: str | None = None
    stats: dict[str, int | float]
    errors: list[str]
    coverage: dict = Field(default_factory=dict)
    source_links: list[SourceLink] = Field(default_factory=list)
    disclaimer: str = (
        "Provisional leads are unresolved research clues, not manual candidates. "
        "Candidate links only. Manual contents, vehicle applicability, availability, "
        "safety and reuse rights have not been validated. No manual bodies are downloaded."
    )

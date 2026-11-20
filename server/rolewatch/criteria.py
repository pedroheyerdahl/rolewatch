"""Search criteria: the one definition of the work the candidate wants.

Discovery queries, deterministic gates and the model prompt all read this.
Location is fixed to remote work from Brazil; the collector proves it in code.
"""
from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator

Term = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class SearchCriteria(BaseModel):
    titles: list[Term] = Field(max_length=12, default=[
        "Senior Applied AI Engineer", "Senior Agent Systems Engineer", "Forward Deployed AI Engineer",
        "Hands-on AI Architect", "Staff Data Engineer", "Principal Data Engineer", "Technical Head of Data",
    ])
    skills: list[Term] = Field(max_length=24, default=[
        "Production agent orchestration", "Agent runtime", "Context engineering", "Hybrid retrieval",
        "Knowledge graphs", "RAG", "MCP infrastructure", "LLM and agent evaluation",
        "AI product infrastructure", "Data platform architecture", "Technical data platform ownership",
    ])
    avoid: list[Term] = Field(max_length=12, default=[
        "Site reliability, on-call and incident operations", "Presales and solutions selling",
        "General product engineering where AI is incidental",
    ])
    salary_reference: int = Field(default=144_000, gt=0, le=10_000_000)
    salary_preferred: int = Field(default=185_000, gt=0, le=10_000_000)

    @field_validator("titles", "skills", "avoid")
    @classmethod
    def deduplicate(cls, terms):
        unique = {}
        for term in terms:
            unique.setdefault(term.casefold(), term)
        return list(unique.values())

    @model_validator(mode="after")
    def consistent(self):
        # Titles only guide discovery. Screening matches a posting against the wanted work.
        if not self.skills:
            raise ValueError("Add the work you want.")
        if self.salary_preferred < self.salary_reference:
            raise ValueError("Preferred salary must be at least the reference.")
        return self


def criteria_from(profile: dict) -> dict:
    return SearchCriteria(**profile.get("criteria", {})).model_dump()


def configured_queries(profile: dict) -> list[tuple[str, str]]:
    """Each target term appears in one bounded query. Discovery only."""
    criteria = criteria_from(profile)
    plan = []
    for field, label, batch_size in (("titles", "Target roles", 4), ("skills", "Target work", 8)):
        terms = criteria[field]
        groups = [terms[i:i + batch_size] for i in range(0, len(terms), batch_size)]
        for index, group in enumerate(groups, 1):
            suffix = f" {index}" if len(groups) > 1 else ""
            plan.append((label + suffix, "Employer job postings for any of: " + "; ".join(group)))
    return plan

"""Search preferences, distinct from verified experience."""
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator

DEFAULT_TITLES = [
    "Senior Applied AI Engineer", "Senior Agent Systems Engineer", "Forward Deployed AI Engineer",
    "Hands-on AI Architect", "Staff Data Engineer", "Principal Data Engineer", "Technical Head of Data",
]
DEFAULT_SKILLS = [
    "Production agent orchestration", "Agent runtime", "Context engineering", "Hybrid retrieval",
    "Knowledge graphs", "RAG", "MCP infrastructure", "LLM and agent evaluation",
    "AI product infrastructure", "Data platform architecture", "Technical data platform ownership",
]
Term = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class SearchCriteria(BaseModel):
    titles: list[Term] = Field(max_length=12)
    skills: list[Term] = Field(max_length=24)
    country: Literal["Brazil"] = "Brazil"
    salary_reference: int = Field(gt=0, le=10_000_000)
    salary_preferred: int = Field(gt=0, le=10_000_000)

    @field_validator("titles", "skills")
    @classmethod
    def deduplicate(cls, terms):
        unique = {}
        for term in terms:
            unique.setdefault(term.casefold(), term)
        return list(unique.values())

    @model_validator(mode="after")
    def consistent(self):
        if not self.titles and not self.skills:
            raise ValueError("Add a target title or skill.")
        if self.salary_preferred < self.salary_reference:
            raise ValueError("Preferred salary must be at least the reference.")
        return self


def criteria_from(profile: dict) -> dict:
    targets = profile.get("criteria", {})
    return {
        "titles": targets.get("titles", DEFAULT_TITLES),
        "skills": targets.get("skills", DEFAULT_SKILLS),
        "country": profile["country"],
        "salary_reference": profile["salary_reference"],
        "salary_preferred": profile["salary_preferred"],
    }


def set_criteria(profile: dict, criteria: SearchCriteria) -> dict:
    data = criteria.model_dump()
    profile = {**profile, **{key: data[key] for key in ("country", "salary_reference", "salary_preferred")}}
    targets = {key: data[key] for key in ("titles", "skills")}
    if targets != {"titles": DEFAULT_TITLES, "skills": DEFAULT_SKILLS}:
        profile["criteria"] = targets
    else:
        profile.pop("criteria", None)
    return profile


def configured_queries(profile: dict) -> list[tuple[str, str]]:
    """Each configured term appears in one bounded query. Discovery only."""
    prefs = criteria_from(profile)
    plan = []
    for field, label, batch_size in (("titles", "Target roles", 4), ("skills", "Target work", 8)):
        terms = prefs[field]
        groups = [terms[i:i + batch_size] for i in range(0, len(terms), batch_size)]
        for index, group in enumerate(groups, 1):
            suffix = f" {index}" if len(groups) > 1 else ""
            plan.append((label + suffix, "Senior employer job postings matching any of: " + "; ".join(group)))
    return plan

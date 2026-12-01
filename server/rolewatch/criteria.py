"""Search criteria: the one definition of the work the candidate wants.

Discovery and screening read the same saved Search Brief.
Location and compensation preferences are applied to each posting.
"""
from typing import Annotated, Literal
from .collector import _COUNTRIES

from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator

Term = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
DATA_WORK = "Build and own production data pipelines, platforms, analytics models, or data architecture"
AGENT_WORK = "Own applied AI agent runtimes, orchestration, context, retrieval, MCP, or evaluation"
OFF_TARGET_WORK = "General backend or product work, predictive modeling, and computer vision as the primary job"


class SearchCriteria(BaseModel):
    titles: list[Term] = Field(max_length=12, default=[
        "Senior Applied AI Engineer", "Senior Agent Systems Engineer", "Forward Deployed AI Engineer",
        "Hands-on AI Architect", "Staff Data Engineer", "Principal Data Engineer", "Technical Head of Data",
        "Senior Data Engineer", "Senior Data Platform Engineer", "Data Architect", "Analytics Engineer",
    ])
    skills: list[Term] = Field(max_length=24, default=[DATA_WORK, AGENT_WORK])
    avoid: list[Term] = Field(max_length=12, default=[
        "Site reliability, on-call and incident operations", "Presales and solutions selling",
        OFF_TARGET_WORK,
    ])
    residence: str = Field(default="BR", pattern=r"^[A-Z]{2}$")
    authorized: list[str] = Field(default_factory=list, max_length=20)
    employer_preference: Literal["any", "abroad", "exclude-local"] = "any"
    salary_minimum: int = Field(default=108_000, gt=0, le=10_000_000)
    salary_target: int = Field(default=185_000, gt=0, le=10_000_000)
    pay_period: Literal["annual", "monthly"] = "annual"
    salary_reference: int = Field(default=144_000, gt=0, le=10_000_000)
    salary_preferred: int = Field(default=185_000, gt=0, le=10_000_000)

    @model_validator(mode="before")
    @classmethod
    def migrate_salary(cls, value):
        value = dict(value)
        if ("salary_minimum" not in value and "salary_target" not in value
                and value.get("salary_preferred", 185000) < value.get("salary_reference", 144000)):
            raise ValueError("Preferred salary must be at least the reference.")
        if "salary_minimum" not in value and "salary_reference" in value:
            value["salary_minimum"] = round(value["salary_reference"] * 0.75)
        if "salary_target" not in value and "salary_preferred" in value:
            value["salary_target"] = value["salary_preferred"]
        return value

    @field_validator("residence")
    @classmethod
    def valid_residence(cls, country):
        if country not in _COUNTRIES["names"]:
            raise ValueError("Unknown country")
        return country

    @field_validator("authorized")
    @classmethod
    def valid_authorizations(cls, countries):
        if any(country not in _COUNTRIES["names"] for country in countries):
            raise ValueError("Use two-letter country codes")
        return list(dict.fromkeys(countries))

    @field_validator("titles", "skills", "avoid")
    @classmethod
    def deduplicate(cls, terms):
        unique = {}
        for term in terms:
            unique.setdefault(term.casefold(), term)
        return list(unique.values())

    @model_validator(mode="after")
    def consistent(self):
        if self.salary_target < self.salary_minimum:
            raise ValueError("Target salary must be at least the minimum.")
        return self


def criteria_from(profile: dict) -> dict:
    return SearchCriteria(**profile.get("criteria", {})).model_dump()



def migrate_work_criteria(saved: dict) -> dict:
    """Correct the previously shipped work preferences without changing custom terms."""
    criteria = {**saved}
    predictive = "senior hands-on data product engineering, including production pipelines and predictive models"
    translations = {
        predictive: DATA_WORK,
        "data platform architecture": DATA_WORK,
        "technical data platform ownership": DATA_WORK,
        "production data architecture, including substantive domain modeling and database schema design": DATA_WORK,
        **dict.fromkeys(("production agent orchestration", "agent runtime", "context engineering",
                        "hybrid retrieval", "knowledge graphs", "rag", "mcp infrastructure",
                        "llm and agent evaluation", "ai product infrastructure"), AGENT_WORK),
        "general product engineering where ai is incidental": OFF_TARGET_WORK,
    }
    skills = {item.casefold() for item in saved.get("skills", [])}
    legacy_default = {"production agent orchestration", "agent runtime", "context engineering",
                      "hybrid retrieval", "knowledge graphs", "rag", "mcp infrastructure",
                      "llm and agent evaluation", "ai product infrastructure",
                      "data platform architecture", "technical data platform ownership"}
    if predictive not in skills and not legacy_default <= skills:
        return criteria
    if "titles" in saved:
        criteria["titles"] = [item for item in saved.get("titles", []) if item.casefold() != "senior data scientist"]
    for field in ("skills", "avoid"):
        if field in criteria:
            criteria[field] = list(dict.fromkeys(translations.get(item.casefold(), item) for item in criteria[field]))
    return criteria

"""Search criteria: the one definition of the work the candidate wants.

Discovery queries, deterministic gates and the model prompt all read this.
Location and compensation preferences are applied to each posting.
"""
from typing import Annotated, Literal
from .collector import _COUNTRIES

from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator

Term = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
WorkTarget = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=220)]
DATA_WORK = ("Data engineering and architecture: own production data pipelines, warehouses, "
             "data models, database schemas or data platforms")
AGENT_WORK = ("Applied AI and agent engineering: build production agents, runtimes, orchestration, "
              "context and retrieval systems, knowledge graphs, MCP infrastructure or agent evaluation")
OFF_TARGET_WORK = ("General backend or product engineering with incidental data or AI; "
                   "data science, predictive modeling and computer vision as the primary work")


class SearchCriteria(BaseModel):
    titles: list[Term] = Field(max_length=12, default=[
        "Senior Data Engineer", "Senior Data Platform Engineer", "Staff Data Engineer",
        "Principal Data Engineer", "Data Architect", "Technical Head of Data", "Analytics Engineer",
        "Senior Applied AI Engineer", "Senior Agent Systems Engineer", "Forward Deployed AI Engineer",
        "Hands-on AI Architect",
    ])
    skills: list[WorkTarget] = Field(max_length=24, default=[DATA_WORK, AGENT_WORK])
    avoid: list[WorkTarget] = Field(max_length=12, default=[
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
    """Replace the previous built-in work terms in the active brief; keep custom terms."""
    criteria = SearchCriteria(**saved).model_dump()
    old_predictive_target = "senior hands-on data product engineering, including production pipelines and predictive models"
    previous_data = {
        "data platform architecture", "technical data platform ownership",
        old_predictive_target,
        "production data architecture, including substantive domain modeling and database schema design",
    }
    previous_agent = {
        "production agent orchestration", "agent runtime", "context engineering", "hybrid retrieval",
        "knowledge graphs", "rag", "mcp infrastructure", "llm and agent evaluation", "ai product infrastructure",
    }
    old_skills = {term.casefold() for term in criteria["skills"]}
    default_titles = set(SearchCriteria.model_fields["titles"].default) - {"Analytics Engineer"}
    if old_predictive_target in old_skills or default_titles <= set(criteria["titles"]):
        criteria["titles"] = [title for title in criteria["titles"] if title.casefold() != "senior data scientist"]
    criteria["skills"] = [
        *([DATA_WORK] if old_skills & previous_data else []),
        *([AGENT_WORK] if old_skills & previous_agent else []),
        *(term for term in criteria["skills"] if term.casefold() not in previous_data | previous_agent),
    ]
    criteria["avoid"] = [OFF_TARGET_WORK if term.casefold() == "general product engineering where ai is incidental"
                         else term for term in criteria["avoid"]]
    return SearchCriteria(**criteria).model_dump()


def _search_queries(profile, title_batch, work_batch, title_label, work_label, prefix):
    criteria = criteria_from(profile)
    residence = criteria["residence"]
    location = "Brazil, Latin America, LATAM, Americas" if residence == "BR" else _COUNTRIES["names"][residence]
    plan = []
    for field, label, size in (("titles", title_label, title_batch), ("skills", work_label, work_batch)):
        terms = sorted(criteria[field], key=str.casefold)
        for offset in range(0, len(terms), size):
            suffix = f" {offset // size + 1}" if len(terms) > size else ""
            roles = "; ".join(terms[offset:offset + size])
            plan.append((label + suffix, f"{prefix}{roles}. Remote from {location} or worldwide."))
    return plan


def configured_queries(profile: dict) -> list[tuple[str, str]]:
    return _search_queries(profile, 4, 8, "Target roles", "Target work", "Employer job postings for any of: ")


def open_web_queries(profile: dict) -> list[tuple[str, str]]:
    return _search_queries(profile, 6, 8, "Open web roles", "Open web work", "Remote jobs for ")

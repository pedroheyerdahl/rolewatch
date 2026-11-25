"""Search criteria: the one definition of the work the candidate wants.

Discovery queries, deterministic gates and the model prompt all read this.
Location and compensation preferences are applied to each posting.
"""
from typing import Annotated, Literal
from .collector import _COUNTRIES

from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator

Term = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
DATA_TITLES = ("Senior Data Engineer", "Senior Data Platform Engineer", "Data Architect", "Senior Data Scientist")


class SearchCriteria(BaseModel):
    titles: list[Term] = Field(max_length=12, default=[
        "Senior Applied AI Engineer", "Senior Agent Systems Engineer", "Forward Deployed AI Engineer",
        "Hands-on AI Architect", "Staff Data Engineer", "Principal Data Engineer", "Technical Head of Data",
        *DATA_TITLES,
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


def configured_queries(profile: dict) -> list[tuple[str, str]]:
    """Each target term appears in one bounded query. Discovery only."""
    criteria = criteria_from(profile)
    plan = []
    independent = {title.casefold() for title in DATA_TITLES}
    for field, label, batch_size in (("titles", "Target roles", 4), ("skills", "Target work", 8)):
        terms = sorted((term for term in criteria[field] if field != "titles" or term.casefold() not in independent), key=str.casefold)
        groups = [terms[i:i + batch_size] for i in range(0, len(terms), batch_size)]
        for index, group in enumerate(groups, 1):
            suffix = f" {index}" if len(groups) > 1 else ""
            plan.append((label + suffix, "Employer job postings for any of: " + "; ".join(group) + ". Remote from " + _COUNTRIES["names"].get(criteria["residence"], criteria["residence"]) + " or worldwide."))
    country = _COUNTRIES["names"][criteria["residence"]]
    location = "Brazil, Latin America, LATAM, Americas" if criteria["residence"] == "BR" else country
    for title in sorted((term for term in criteria["titles"] if term.casefold() in independent), key=str.casefold):
        plan.append((f"Target role: {title}", f"Employer job postings for {title}. Remote from {location} or worldwide."))
    return plan


def open_web_queries(profile: dict) -> list[tuple[str, str]]:
    """Build a bounded, employer-blind search plan from the saved criteria."""
    criteria = criteria_from(profile)
    country = _COUNTRIES["names"][criteria["residence"]]
    location = "Brazil, Latin America, LATAM, Americas" if criteria["residence"] == "BR" else country
    plan = []
    def add(label, terms):
        plan.append((label, f"Remote jobs for {terms}. Remote from {location} or worldwide."))

    for offset in range(0, len(criteria["titles"]), 6):
        add(f"Open web roles {offset // 6 + 1}", "; ".join(criteria["titles"][offset:offset + 6]))

    remaining = list(criteria["skills"])
    families = (
        ("AI research and evaluation", ("evaluation", "evals", "ai research", "machine learning research"),
         "AI research engineer or research engineer for LLM evaluation"),
        ("Analytics engineering", ("data model", "data platform", "analytics engineer"),
         "Analytics engineer or data platform engineer"),
    )
    for label, triggers, variants in families:
        matches = [term for term in remaining if any(trigger in term.casefold() for trigger in triggers)]
        title_match = any(trigger in title.casefold() for title in criteria["titles"] for trigger in triggers)
        if label == "AI research and evaluation" and not any(
            word in (" " + term.casefold() + " ")
            for term in criteria["titles"] + criteria["skills"]
            for word in (" ai ", "llm", "agent", "machine learning")
        ):
            continue
        if matches or title_match:
            if label == "AI research and evaluation" and any(
                phrase in term.casefold() for term in criteria["titles"] + criteria["skills"]
                for phrase in ("data engineer", "data platform", "data pipeline")
            ):
                variants = "AI research and LLM evaluation engineering production data pipelines experiments"
            add(f"Open web {label}", variants + ("; " + "; ".join(matches) if matches else ""))
            remaining = [term for term in remaining if term not in matches]
    if remaining:
        add("Open web work", "; ".join(remaining))
    return plan

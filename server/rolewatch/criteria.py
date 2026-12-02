"""Search criteria: the one definition of the work the candidate wants.

Discovery and screening read the same saved Search Brief.
Location and compensation preferences are applied to each posting.
"""
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator

from .collector import _COUNTRIES

Term = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
WorkStatement = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
EmploymentType = Literal["full-time", "part-time", "contract", "temporary", "internship", "volunteer", "other"]
EMPLOYER_REGIONS = {
    "AFRICA": "Africa", "AMERICAS": "Americas", "ANTARCTICA": "Antarctica",
    "ASIA": "Asia", "EUROPE": "Europe", "OCEANIA": "Oceania",
}
# Membership in countries.json follows Unicode CLDR's geographic subregions.
EMPLOYER_SUBREGIONS = {
    "AUSTRALIA_NZ": "Australia and New Zealand", "CARIBBEAN": "Caribbean",
    "CENTRAL_AMERICA": "Central America", "CENTRAL_ASIA": "Central Asia",
    "EASTERN_AFRICA": "Eastern Africa", "EASTERN_ASIA": "Eastern Asia", "EASTERN_EUROPE": "Eastern Europe",
    "MELANESIA": "Melanesia", "MICRONESIA": "Micronesia", "MIDDLE_AFRICA": "Middle Africa",
    "NORTHERN_AFRICA": "Northern Africa", "NORTHERN_AMERICA": "Northern America",
    "NORTHERN_EUROPE": "Northern Europe", "POLYNESIA": "Polynesia", "SOUTH_AMERICA": "South America",
    "SOUTHEASTERN_ASIA": "South-Eastern Asia", "SOUTHERN_AFRICA": "Southern Africa",
    "SOUTHERN_ASIA": "Southern Asia", "SOUTHERN_EUROPE": "Southern Europe",
    "WESTERN_AFRICA": "Western Africa", "WESTERN_ASIA": "Western Asia", "WESTERN_EUROPE": "Western Europe",
}
LEGACY_EMPLOYER_REGIONS = {
    "LATAM": "Latin America", "EMEA": "Europe, Middle East and Africa",
    "APAC": "Asia-Pacific", "NORTH_AMERICA": "North America",
}
EMPLOYER_LOCATION_NAMES = _COUNTRIES["names"] | EMPLOYER_REGIONS | EMPLOYER_SUBREGIONS | LEGACY_EMPLOYER_REGIONS
DATA_WORK = "Build and own production data pipelines, platforms, analytics models, or data architecture"
AGENT_WORK = "Own applied AI agent runtimes, orchestration, context, retrieval, MCP, or evaluation"
OFF_TARGET_WORK = "General backend or product work, predictive modeling, and computer vision as the primary job"


class SearchCriteria(BaseModel):
    titles: list[Term] = Field(max_length=12, default=[
        "Senior Applied AI Engineer", "Senior Agent Systems Engineer", "Forward Deployed AI Engineer",
        "Hands-on AI Architect", "Staff Data Engineer", "Principal Data Engineer", "Technical Head of Data",
        "Senior Data Engineer", "Senior Data Platform Engineer", "Data Architect", "Analytics Engineer",
    ])
    skills: list[WorkStatement] = Field(max_length=24, default=[DATA_WORK, AGENT_WORK])
    avoid: list[Term] = Field(max_length=12, default=[
        "Site reliability, on-call and incident operations", "Presales and solutions selling",
        OFF_TARGET_WORK,
    ])
    residence: str = Field(default="BR", pattern=r"^[A-Z]{2}$")
    authorized: list[str] = Field(default_factory=list)
    employer_location_mode: Literal["any", "include", "exclude", "prefer-outside"] = "any"
    employer_locations: list[str] = Field(default_factory=list)
    employment_types: list[EmploymentType] = Field(default_factory=list)
    excluded_posting_languages: list[Annotated[str, StringConstraints(pattern=r"^[a-z]{2}(?:-[a-z]{2})?$")]] = Field(default_factory=list)
    exclude_local_payroll: bool = False
    salary_minimum: int = Field(default=108_000, gt=0, le=10_000_000)
    salary_target: int = Field(default=185_000, gt=0, le=10_000_000)
    pay_period: Literal["annual", "monthly"] = "annual"
    salary_reference: int = Field(default=144_000, gt=0, le=10_000_000)
    salary_preferred: int = Field(default=185_000, gt=0, le=10_000_000)

    @model_validator(mode="before")
    @classmethod
    def migrate_preferences(cls, value):
        value = dict(value)
        if "employer_location_mode" not in value:
            old_location = legacy_employer_location(value)
            if old_location:
                value["employer_location_mode"], value["employer_locations"] = old_location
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

    @field_validator("employer_locations")
    @classmethod
    def valid_employer_locations(cls, locations):
        if any(location not in EMPLOYER_LOCATION_NAMES for location in locations):
            raise ValueError("Unknown employer country or region")
        return list(dict.fromkeys(locations))

    @field_validator("employment_types", "excluded_posting_languages")
    @classmethod
    def unique_filters(cls, values):
        return list(dict.fromkeys(values))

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
        if self.employer_location_mode == "any" or not self.employer_locations:
            self.employer_location_mode = "any"
            self.employer_locations = []
        return self


def legacy_employer_location(criteria):
    mode = {"exclude-local": "exclude", "abroad": "prefer-outside"}.get(criteria.get("employer_preference"))
    if mode:
        return mode, [criteria.get("residence", "BR")]
    return None


def employer_location_rule(criteria):
    mode = criteria.get("employer_location_mode")
    locations = criteria.get("employer_locations", [])
    if mode is None and (legacy := legacy_employer_location(criteria)):
        mode, locations = legacy
    countries = {code for location in locations for code in _COUNTRIES["regions"].get(location, (location,))}
    return mode or "any", countries


def criteria_from(profile: dict) -> dict:
    if "criteria" in profile:
        return SearchCriteria(**profile["criteria"]).model_dump()
    return SearchCriteria(titles=[], skills=[], avoid=[]).model_dump()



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

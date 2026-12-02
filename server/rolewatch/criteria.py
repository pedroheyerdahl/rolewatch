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
BELOW_MINIMUM_REASON = "The published comparable annual maximum is below your minimum."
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


class SearchCriteria(BaseModel):
    titles: list[Term] = Field(default_factory=list, max_length=12)
    skills: list[WorkStatement] = Field(default_factory=list, max_length=24)
    avoid: list[Term] = Field(default_factory=list, max_length=12)
    residence: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")
    authorized: list[str] = Field(default_factory=list)
    employer_locations: list[str] = Field(default_factory=list)
    employment_types: list[EmploymentType] = Field(default_factory=list)
    excluded_posting_languages: list[Annotated[str, StringConstraints(pattern=r"^[a-z]{2}(?:-[a-z]{2})?$")]] = Field(default_factory=list)
    exclude_local_payroll: bool = False
    salary_minimum: int | None = Field(default=None, gt=0, le=10_000_000)
    salary_target: int | None = Field(default=None, gt=0, le=10_000_000)
    pay_period: Literal["annual", "monthly"] = "annual"
    # Old profiles still use these inputs to recover their saved pay preferences.
    salary_reference: int | None = Field(default=None, gt=0, le=10_000_000, exclude=True)
    salary_preferred: int | None = Field(default=None, gt=0, le=10_000_000, exclude=True)

    @model_validator(mode="before")
    @classmethod
    def migrate_preferences(cls, value):
        value = dict(value)
        if value.get("employer_location_mode", "include") != "include":
            value.pop("employer_locations", None)
        reference = value.get("salary_reference")
        preferred = value.get("salary_preferred")
        if ("salary_minimum" not in value and "salary_target" not in value
                and reference is not None and preferred is not None and preferred < reference):
            raise ValueError("Preferred salary must be at least the reference.")
        if "salary_minimum" not in value and reference is not None:
            value["salary_minimum"] = round(reference * 0.75)
        if "salary_target" not in value and preferred is not None:
            value["salary_target"] = preferred
        return value

    @field_validator("residence")
    @classmethod
    def valid_residence(cls, country):
        if country is not None and country not in _COUNTRIES["names"]:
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
        if (self.salary_target is not None and self.salary_minimum is not None
                and self.salary_target < self.salary_minimum):
            raise ValueError("Target salary must be at least the minimum.")
        return self


def employer_countries(locations):
    return {code for location in locations for code in _COUNTRIES["regions"].get(location, (location,))}


def has_retired_employer_exclusions(criteria: dict) -> bool:
    if "employer_location_mode" in criteria:
        return criteria["employer_location_mode"] == "exclude" and bool(criteria.get("employer_locations"))
    return criteria.get("employer_preference") == "exclude-local"


def criteria_from(profile: dict) -> dict:
    return SearchCriteria(**profile.get("criteria", {})).model_dump()


def screening_criteria(profile: dict) -> dict:
    return {key: value for key, value in criteria_from(profile).items()
            if key not in ("pay_period", "salary_target")}


def quoted_pay_below_minimum(maximum, minimum, quote) -> bool:
    return (maximum is not None and minimum is not None and maximum < minimum
            and any(character.isdecimal() for character in quote or ""))


def search_setup_error(criteria: dict) -> str | None:
    if not criteria["residence"]:
        return "Choose your country of residence in Search preferences."
    if criteria["salary_minimum"] is None:
        return "Set your minimum pay in Search preferences."
    if not criteria["skills"]:
        return "Add the work you want in Search preferences."
    return None

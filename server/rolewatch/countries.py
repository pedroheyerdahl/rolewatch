"""Country names and regions shared by search, screening, and board readers."""
import json
import unicodedata
from pathlib import Path

COUNTRIES = json.loads(Path(__file__).with_name("countries.json").read_text())
COUNTRY_CODES_BY_NAME = {name.casefold(): code for code, name in COUNTRIES["names"].items()} | {"brasil": "BR"}
# US states and Canadian provinces by code and name, which boards write after a city without the country.
SUBDIVISION_COUNTRIES = {key.casefold(): country for country, subdivisions in COUNTRIES["subdivisions"].items()
                         for code, name in subdivisions.items() for key in (code, name)}
# The country of each city of 15,000 people or more. A name several cities share is the most populous one's.
CITY_COUNTRIES = json.loads(Path(__file__).with_name("city_countries.json").read_text(encoding="utf-8"))["cities"]


def folded(value):
    """Case and accents removed, as city names are keyed."""
    return "".join(char for char in unicodedata.normalize("NFKD", value.casefold()) if not unicodedata.combining(char))


def country_code(value, *, allow_iso_code=True):
    if not isinstance(value, str):
        return None
    value = value.strip()
    if allow_iso_code and value in COUNTRIES["names"]:
        return value
    return {"us": "US", "usa": "US", "uk": "GB"}.get(
        value.casefold().replace(".", ""), COUNTRY_CODES_BY_NAME.get(value.casefold()),
    )

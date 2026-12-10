"""Country names and regions shared by search, screening, and board readers."""
import json
import unicodedata
from pathlib import Path


def folded(value):
    """Case and accents removed, as city and country names are matched."""
    return "".join(char for char in unicodedata.normalize("NFKD", value.casefold()) if not unicodedata.combining(char))


COUNTRIES = json.loads(Path(__file__).with_name("countries.json").read_text())
COUNTRY_CODES_BY_NAME = {name.casefold(): code for code, name in COUNTRIES["names"].items()} | {"brasil": "BR"}
COUNTRY_CODES_BY_FOLDED_NAME = {folded(name): code for name, code in COUNTRY_CODES_BY_NAME.items()}
# US states and Canadian provinces by name, in any case and with or without accents, and by code, in capitals as boards write them, so the `de` of
# `Rio de Janeiro` is no Delaware. Boards write them after a city without the country.
SUBDIVISION_COUNTRIES = {key: country for country, subdivisions in COUNTRIES["subdivisions"].items()
                         for code, name in subdivisions.items() for key in (code, folded(name))}


def subdivision_country(name):
    return SUBDIVISION_COUNTRIES.get(name) or SUBDIVISION_COUNTRIES.get(folded(name))


# For each name of a city of 15,000 people or more, the countries that have one, most populous first, among the
# countries screening knows.
CITY_COUNTRIES = {name: supported for name, countries in
                  json.loads(Path(__file__).with_name("city_countries.json").read_text(encoding="utf-8"))["cities"].items()
                  if (supported := [country for country in countries if country in COUNTRIES["names"]])}
# Country names that are also US states, so a place written with one names no country for certain.
STATE_NAMES = frozenset({"georgia"})


def country_code(value, *, allow_iso_code=True):
    if not isinstance(value, str):
        return None
    value = value.strip()
    if allow_iso_code and value in COUNTRIES["names"]:
        return value
    # A three-letter code, in capitals as boards write it in labels such as `CZE - Remote`, is no US state or word.
    if value in COUNTRIES["alpha3"]:
        return COUNTRIES["alpha3"][value]
    return {"us": "US", "usa": "US", "uk": "GB"}.get(
        value.casefold().replace(".", ""),
        COUNTRY_CODES_BY_FOLDED_NAME.get(folded(value)),
    )

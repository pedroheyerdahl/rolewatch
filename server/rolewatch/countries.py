"""Country names and regions shared by search settings, screening, and the posting readers."""
import json
import re
import unicodedata
from pathlib import Path
from typing import Annotated

from pydantic import AfterValidator


def folded(value):
    """Case and accents removed, as city and country names are matched."""
    return "".join(char for char in unicodedata.normalize("NFKD", value.casefold()) if not unicodedata.combining(char))


COUNTRIES = json.loads(Path(__file__).with_name("countries.json").read_text())


def spellings(name):
    """The ways a country's name is written: the list writes `&` and `St.` where others write `and` and `Saint`."""
    return dict.fromkeys([name, name.replace(" & ", " and "), name.replace("St. ", "Saint "), name.replace("St. ", "St ")])


# Every name a country goes by: its short name, also as others spell it, and its official or former names, such as
# `United States of America`, `Czech Republic`, or `Viet Nam`.
COUNTRY_CODES_BY_NAME = {spelling.casefold(): code
                         for name, code in [*((name, code) for code, name in COUNTRIES["names"].items()),
                                            *COUNTRIES["aliases"].items()]
                         for spelling in spellings(name)}


def known_country(code: str) -> str:
    if code not in COUNTRIES["names"]:
        raise ValueError("Use a two-letter country code")
    return code


Country = Annotated[str, AfterValidator(known_country)]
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
# The countries of each region, by the names postings use, including groups of the regions above.
REGION_GROUPS = {"latin america": ("SOUTH_AMERICA", "CENTRAL_AMERICA", "CARIBBEAN"),
                 "latam": ("SOUTH_AMERICA", "CENTRAL_AMERICA", "CARIBBEAN"),
                 "north america": ("NORTHERN_AMERICA", "CENTRAL_AMERICA", "CARIBBEAN"),
                 "namer": ("NORTHERN_AMERICA",), "emea": ("EUROPE", "AFRICA", "WESTERN_ASIA"),
                 "apac": ("ASIA", "OCEANIA")}
REGIONS = {name.casefold(): COUNTRIES["regions"][key]
           for key, name in (EMPLOYER_REGIONS | EMPLOYER_SUBREGIONS).items()} | {
    name: [code for key in keys for code in COUNTRIES["regions"][key]] for name, keys in REGION_GROUPS.items()} | {
    # The European Union's member states, which no geographic region matches.
    name: COUNTRIES["regions"]["EUROPEAN_UNION"] for name in ("eu", "european union")}


# A country or region named in prose, for example "Brazil-based" or "within Europe".
NAMED_AREA = re.compile(
    rf"(?<!\w)(?:{'|'.join(map(re.escape, [*COUNTRY_CODES_BY_NAME, *REGIONS]))}|(?-i:US|USA|UK|EU|LATAM|EMEA|APAC))(?!\w)", re.I)


def region(name):
    """The countries of a world region, also when named by its adjective, as `Eastern European` names Eastern
    Europe and `Latin American` Latin America, or numbered into hiring groups, as `LatAm 2` and `Eastern Europe 11`."""
    key = " ".join(re.sub(r"\s+#?\d{1,2}$", "", name.casefold()).split())
    return REGIONS.get(key) or (key.endswith("n") and (REGIONS.get(key[:-1]) or REGIONS.get(key[:-2]))) or None


COUNTRY_CODES_BY_FOLDED_NAME = {folded(name): code for name, code in COUNTRY_CODES_BY_NAME.items()}
# US states and Canadian provinces by name, in any case and with or without accents, and by code, in capitals as boards write them, so the `de` of
# `Rio de Janeiro` is no Delaware. Boards write them after a city without the country.
SUBDIVISION_COUNTRIES = {key: country for country, subdivisions in COUNTRIES["subdivisions"].items()
                         for code, name in subdivisions.items() for key in (code, folded(name))}


def subdivision_country(name):
    return SUBDIVISION_COUNTRIES.get(name) or SUBDIVISION_COUNTRIES.get(folded(name))


_CITIES = json.loads(Path(__file__).with_name("city_countries.json").read_text(encoding="utf-8"))
# For each name of a city of 15,000 people or more, its own or another Latin-script one (see city_names.py), the
# countries that have one, most populous first, among the countries screening knows.
CITY_COUNTRIES = {name: supported for name, countries in _CITIES["cities"].items()
                  if (supported := [country for country in countries if country in COUNTRIES["names"]])}
# The names of cities of 100,000 people or more: the only city names a word inside a longer label can stand for.
MAJOR_CITIES = frozenset(_CITIES["major"])
# Country names that are also US states, so a place written with one names no country for certain.
STATE_NAMES = frozenset({"georgia"})


def country_code(value, *, allow_iso_code=True):
    if not isinstance(value, str):
        return None
    value = value.strip()
    if allow_iso_code and value in COUNTRIES["names"]:
        return value
    return {"us": "US", "usa": "US", "uk": "GB", "uae": "AE"}.get(
        value.casefold().replace(".", ""),
        COUNTRY_CODES_BY_FOLDED_NAME.get(folded(value)),
    )


def country_named(name, *, allow_iso_code=False):
    """The country a name stands for, as any list spells it, or as a two-letter code where the caller allows it. A
    name that is also a US state, such as Georgia, names no country for certain."""
    if not isinstance(name, str) or name.strip().casefold() in STATE_NAMES:
        return None
    return country_code(name, allow_iso_code=allow_iso_code)


def state_countries(places):
    """For each place, the country of the US state or Canadian province it names, by name or by code as boards write
    it, else None, as `FL, NY, and TX` are all in the United States. A place that is also a country, as the code `GA`
    is Gabon's and the name Georgia is a country's, is the state only beside a place that is surely a state of the same
    country, as in `FL, GA`."""
    sure = {state for place in places if (state := subdivision_country(place)) and not country_code(place)}
    return [state if (state := subdivision_country(place)) and (state in sure or not country_code(place)) else None
            for place in places]

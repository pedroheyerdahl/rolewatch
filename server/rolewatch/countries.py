"""Country names and regions shared by search, screening, and board readers."""
import json
import unicodedata
from pathlib import Path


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
    return {"us": "US", "usa": "US", "uk": "GB", "uae": "AE"}.get(
        value.casefold().replace(".", ""),
        COUNTRY_CODES_BY_FOLDED_NAME.get(folded(value)),
    )


def state_countries(places):
    """For each place, the country of the US state or Canadian province it names, by name or by code as boards write
    it, else None, as `FL, NY, and TX` are all in the United States. A place that is also a country, as the code `GA`
    is Gabon's and the name Georgia is a country's, is the state only beside a place that is surely a state of the same
    country, as in `FL, GA`."""
    sure = {state for place in places if (state := subdivision_country(place)) and not country_code(place)}
    return [state if (state := subdivision_country(place)) and (state in sure or not country_code(place)) else None
            for place in places]

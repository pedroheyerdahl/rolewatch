"""Write city_countries.json, the city names place labels are read by, from GeoNames.

Run with the pinned source: `uv run --group gazetteer python -m rolewatch.city_names`.

Every city of 15,000 people or more is listed by its own name, and every city of 100,000 or more also by the other
Latin-script names GeoNames gives it, such as `Bangalore` for Bengaluru, `Milano` for Milan and `Warszawa` for Warsaw
(other names of smaller towns would triple the table, held in every process, for few labels). An other name never replaces a city's
own name or a country, state or region name: it only fills a name nothing else reads. `major` lists the names of
cities of 100,000 people or more, the only ones a word found inside a longer label may stand for, since a small
city's name is often an ordinary word, as `Summit` or `Hub` are.
"""
import json
import re
from pathlib import Path

from .countries import COUNTRY_CODES_BY_FOLDED_NAME, SUBDIVISION_COUNTRIES, folded, region

SOURCE = ("GeoNames cities15000 (CC BY 4.0, https://creativecommons.org/licenses/by/4.0/legalcode.en), via "
          "geonamescache 3.0.2: each accent-folded city name lists the countries that have a city of that name, most "
          "populous first")
MAJOR_POPULATION = 100_000
# A capitalized name in Latin letters: GeoNames writes transliterations from other scripts in lowercase.
OTHER_NAME = re.compile(r"[A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-öø-ÿĀ-ž' .-]{3,}")


def city_names(cities):
    """The countries of each city name, most populous first, and the names of major cities."""
    cities = sorted(cities, key=lambda city: -city["population"])
    own, other, major = {}, {}, set()

    def add(names, name, city):
        countries = names.setdefault(name, [])
        if city["countrycode"] not in countries:
            countries.append(city["countrycode"])
        if city["population"] >= MAJOR_POPULATION:
            major.add(name)

    for city in cities:
        add(own, folded(city["name"]), city)
    for city in (city for city in cities if city["population"] >= MAJOR_POPULATION):
        for name in filter(OTHER_NAME.fullmatch, city.get("alternatenames", ())):
            key = folded(name)
            if key not in own and key not in COUNTRY_CODES_BY_FOLDED_NAME and key not in SUBDIVISION_COUNTRIES \
                    and not region(key):
                add(other, key, city)
    return own | other, major


def main():
    from geonamescache import GeonamesCache

    names, major = city_names(GeonamesCache(min_city_population=15000).get_cities().values())
    text = (json.dumps({"source": SOURCE}, ensure_ascii=False, separators=(",", ":"))[:-1] + ",\n"
            + json.dumps({"cities": dict(sorted(names.items())), "major": sorted(major)}, ensure_ascii=False,
                         separators=(",", ":"))[1:] + "\n")
    Path(__file__).with_name("city_countries.json").write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()

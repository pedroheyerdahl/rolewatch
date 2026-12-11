"""Regenerate the location data files from standard sources plus gazetteer/overlay.json.

    uv run --group gazetteer python gazetteer/build.py [--check]

Sources: country names from Unicode CLDR (via Babel, BSD-3), ISO 3166 codes and subdivisions from pycountry (LGPL-2.1,
read here only), regions from CLDR's territory containment (UN M49 plus the EU grouping, Unicode licence), cities from
GeoNames (CC BY 4.0, via geonamescache, MIT), and UTC offsets from the IANA time zone database (via tzdata, public
domain). `--check` fails when a committed file differs from what the sources give, instead of writing it.
"""
import argparse
import datetime
import json
import sys
import unicodedata
import urllib.request
import zoneinfo
from importlib import resources
from pathlib import Path

import babel
import geonamescache
import pycountry

HERE = Path(__file__).parent
DATA = HERE.parent / "rolewatch"
CLDR_CONTAINMENT = ("https://raw.githubusercontent.com/unicode-org/cldr-json/{version}.0.0/cldr-json/cldr-core/"
                    "supplemental/territoryContainment.json")
CITY_POPULATION = 15_000
# Cities this large also go by their other Latin-script names, as Munich by `München` and Bengaluru by `Bangalore`.
EXONYM_POPULATION = 100_000
# Country names in the languages of the markets the boards list, beside CLDR's English ones.
LANGUAGES = ("pt", "es", "de", "fr", "it", "nl", "sv", "da", "nb", "fi", "pl")
SOURCE = ("Countries: Unicode CLDR via Babel. Subdivisions: ISO 3166-2 via pycountry. Cities: GeoNames cities15000 "
          "(CC BY 4.0, https://creativecommons.org/licenses/by/4.0/legalcode.en) via geonamescache 3.0.2. Each name is "
          "accent-folded; cities list the countries that have one of that name, most populous first.")


def folded(value):
    """As rolewatch.countries.folded: case and accents removed."""
    return "".join(char for char in unicodedata.normalize("NFKD", value.casefold()) if not unicodedata.combining(char))


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def countries(overlay):
    codes = sorted(country.alpha_2 for country in pycountry.countries)
    english = babel.Locale("en").territories
    names = {code: overlay["names"].get(code, english[code]) for code in codes}
    alpha3 = dict(sorted((country.alpha_3, country.alpha_2) for country in pycountry.countries))
    version = babel.core.get_global("cldr")["version"]
    with urllib.request.urlopen(CLDR_CONTAINMENT.format(version=version), timeout=30) as reply:
        containment = json.load(reply)["supplemental"]["territoryContainment"]

    def members(region):
        if region in names:
            return {region}
        return {code for part in containment.get(region, {}).get("_contains", ()) for code in members(part)}

    regions = {}
    for key, region in overlay["regions"].items():
        if key == "why":
            continue
        change = overlay["region_changes"].get(key, {})
        regions[key] = sorted(members(region) - set(change.get("drop", ())) | set(change.get("add", ())))
    subdivisions = {country: dict(sorted((item.code.split("-")[1], item.name)
                                         for item in pycountry.subdivisions.get(country_code=country)
                                         if item.type in kinds))
                    for country, kinds in (("US", {"State", "District"}), ("CA", {"Province", "Territory"}))}
    lines = [f'  "names": {compact(names)}', f'  "alpha3": {compact(alpha3)}',
             f'  "aliases": {compact(dict(sorted(overlay["aliases"].items())))}',
             '  "regions": {\n' + ",\n".join(f'    "{key}": {compact(value)}' for key, value in regions.items()) + "\n  }",
             f'  "demonyms": {compact(dict(sorted(overlay["demonyms"].items())))}',
             f'  "subdivisions": {compact(subdivisions)}']
    return "{\n" + ",\n".join(lines) + "\n}\n"


def latin(name):
    """A name written in Latin letters and capitalized, as exonyms are, unlike GeoNames' romanized spellings such as
    `mynkn` or airport codes such as `MUC`."""
    return name[:1].isupper() and not name.isupper() and len(name) > 3 and all(
        not char.isalpha() or "LATIN" in unicodedata.name(char, "") for char in name)


def places(countries_text):
    """The gazetteer the location parser reads beyond countries.json: country names in other languages, the
    subdivisions of every country with their codes, and cities with their other names."""
    country_data = json.loads(countries_text)
    english = {folded(name) for name in (*country_data["names"].values(), *country_data["aliases"])}
    city_list = list(geonamescache.GeonamesCache(min_city_population=CITY_POPULATION).get_cities().values())
    main_names = {folded(city["name"]) for city in city_list}
    major = {folded(city["name"]) for city in city_list if city["population"] >= EXONYM_POPULATION}
    subdivisions, codes = {}, {}
    for item in pycountry.subdivisions:
        if item.country_code in country_data["names"]:
            subdivisions.setdefault(folded(item.name), set()).add(item.country_code)
            codes.setdefault(item.code.split("-")[1], set()).add(item.country_code)
    local = {}
    for language in LANGUAGES:
        for code, name in babel.Locale(language).territories.items():
            if code in country_data["names"] and (key := folded(name)) not in english and len(key) > 3:
                local.setdefault(key, set()).add(code)
    # A name that is also a large city's, as Salvador or Columbia, or that names two countries, as Kongo, stays out.
    local = {name: found.pop() for name, found in sorted(local.items()) if len(found) == 1 and name not in major}
    largest = {}
    for city in city_list:
        names = [city["name"]]
        if city["population"] >= EXONYM_POPULATION:
            names += [name for name in city["alternatenames"] if latin(name)]
        for name in dict.fromkeys(map(folded, names)):
            # Another name of a city is no country or other city's own name, as Munich's `Monaco` is not.
            if name != folded(city["name"]) and (name in main_names or name in english or name in local):
                continue
            found = largest.setdefault(name, {})
            found[city["countrycode"]] = max(found.get(city["countrycode"], 0), city["population"])
    data = {"source": SOURCE, "countries": local,
            "subdivisions": {name: sorted(found) for name, found in sorted(subdivisions.items())},
            "codes": {code: sorted(found) for code, found in sorted(codes.items())},
            "cities": {name: sorted(found, key=lambda code: -found[code]) for name, found in sorted(largest.items())}}
    return "{\n" + ",\n".join(f'"{key}":{compact(value)}' for key, value in data.items()) + "\n}\n"


def utc_offsets():
    """Each country's UTC offsets in hours, in winter and summer, over all its zones."""
    zones = {}
    for line in resources.files("tzdata.zoneinfo").joinpath("zone.tab").read_text().splitlines():
        if not line.startswith("#"):
            country, _, zone = line.split("\t")[:3]
            zones.setdefault(country, []).append(zone)
    year = 2026
    offsets = {country: sorted({datetime.datetime(year, month, 1, tzinfo=zoneinfo.ZoneInfo(zone)).utcoffset()
                                .total_seconds() / 3600 for zone in names for month in (1, 7)})
               for country, names in sorted(zones.items())}
    return compact({country: [int(hours) if hours == int(hours) else hours for hours in values]
                    for country, values in offsets.items()}) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="Fail when a committed file differs.")
    args = parser.parse_args()
    overlay = json.loads((HERE / "overlay.json").read_text(encoding="utf-8"))
    stale = []
    country_text = countries(overlay)
    for name, text in (("countries.json", country_text), ("places.json", places(country_text)),
                       ("utc_offsets.json", utc_offsets())):
        path = DATA / name
        if path.exists() and path.read_text(encoding="utf-8") == text:
            continue
        if args.check:
            stale.append(name)
        else:
            path.write_text(text, encoding="utf-8")
            print(f"wrote {path}")
    if stale:
        sys.exit(f"Differs from its sources: {', '.join(stale)}. Run gazetteer/build.py.")


if __name__ == "__main__":
    main()

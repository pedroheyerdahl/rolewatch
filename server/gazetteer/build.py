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
CITY_SOURCE = ("GeoNames cities15000 (CC BY 4.0, https://creativecommons.org/licenses/by/4.0/legalcode.en), via "
               "geonamescache 3.0.2: each accent-folded city name lists the countries that have a city of that name, "
               "most populous first")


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


def cities():
    largest = {}
    for city in geonamescache.GeonamesCache(min_city_population=CITY_POPULATION).get_cities().values():
        found = largest.setdefault(folded(city["name"]), {})
        found[city["countrycode"]] = max(found.get(city["countrycode"], 0), city["population"])
    named = {name: sorted(found, key=lambda code: -found[code]) for name, found in sorted(largest.items())}
    return '{"source":' + json.dumps(CITY_SOURCE, ensure_ascii=False) + ',\n"cities":' + compact(named) + "}\n"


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
    for name, text in (("countries.json", countries(overlay)), ("city_countries.json", cities()),
                       ("utc_offsets.json", utc_offsets())):
        path = DATA / name
        if path.read_text(encoding="utf-8") == text:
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

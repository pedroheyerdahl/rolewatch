"""Country names and regions shared by search, screening, and board readers."""
import json
from pathlib import Path

COUNTRIES = json.loads(Path(__file__).with_name("countries.json").read_text())
COUNTRY_CODES_BY_NAME = {name.casefold(): code for code, name in COUNTRIES["names"].items()} | {"brasil": "BR"}
# Country names that are also US states, so a place written with one names no country for certain.
STATE_NAMES = frozenset({"georgia"})


def country_code(value, *, allow_iso_code=True):
    if not isinstance(value, str):
        return None
    value = value.strip()
    if allow_iso_code and value in COUNTRIES["names"]:
        return value
    return {"us": "US", "usa": "US", "uk": "GB"}.get(
        value.casefold().replace(".", ""), COUNTRY_CODES_BY_NAME.get(value.casefold()),
    )

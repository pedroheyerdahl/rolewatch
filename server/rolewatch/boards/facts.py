"""Board facts: what each board publishes as a field, turned into posting facts.

Every kind in MAPPINGS has one mapping, with the shape of the fields it reads, and any other kind reads as a labelled
page. A mapping reads the saved payload only, so facts are computed when they are needed and no stored posting
changes. When fields in one payload disagree, the mapping decides and emits one claim, and its ref names the field that
won.
"""
import json
import re
import urllib.parse
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation

from ..countries import (CITY_COUNTRIES, COUNTRIES, MAJOR_CITIES, STATE_NAMES, country_code, folded,
                         subdivision_country)
from .. import countries as country_data, posting_facts
from ..posting_facts import WORK_ARRANGEMENTS, PostingFacts
from ..text import pay_sections, word_pattern
from .common import employment_terms, plain

# Labels of employer-defined fields that hold the work mode or the employment type.
MODE_FIELDS = frozenset({"workplace type", "role type", "work arrangement", "location type"})
EMPLOYMENT_FIELDS = frozenset({"employment type", "type of employment", "contract type", "type of contract"})
# Labels also name remote work in words that mean something else in prose.
_LABEL_MODES = {**posting_facts.MODE_WORDS, "remote": (*posting_facts.MODE_WORDS["remote"], "remote-first",
                "virtual", "distributed", "homeworker", "work at home", "working at home")}
_MODE_TERMS = {
    **{re.sub(r"[\W\d_]", "", word.casefold()): mode for mode, words in _LABEL_MODES.items() for word in words},
    "home": "remote", "partiallyremote": "hybrid", "office": "onsite",
    # Oracle tenants' own names for its on-site and remote codes (ORA_ON_SITE, ORA_REMOTE).
    "workfromoffice": "onsite", "fulltimeofficefto": "onsite", "vorort": "onsite",
    "remoteworkrw": "remote",
}
# A mode word inside a location label, before or after the place it describes. Each pattern runs on a trimmed part
# and has one way to match, so a long label from a board costs linear time.
_MODE_WORD = "|".join(sorted({re.escape(word).replace(r"\ ", r"[\s-]+").replace(r"\-", r"[\s-]+")
                               for words in _LABEL_MODES.values() for word in words}, key=len, reverse=True))
_MODE_ANYWHERE = re.compile(rf"\b(?:{_MODE_WORD})\b", re.I)
_MODE_FIRST = re.compile(rf"(?P<mode>{_MODE_WORD})\b", re.I)
_MODE_LAST = re.compile(rf"\W(?P<mode>{_MODE_WORD})\Z", re.I)
# The text from the first word character to the last.
_TRIMMED = re.compile(r"\W*+(?P<core>.*\w)?", re.S)
_ANYWHERE = frozenset({"anywhere", "worldwide", "world wide", "global"})
# A label lists its entries on separate lines or between `|`, `;` or `•`.
_ENTRY_SEPARATOR = re.compile(r"[|;•\n]")
# Brackets, whose list belongs to the place before them, as in `United States (Austin, TX; Seattle, WA; NYC)`.
_BRACKETS = re.compile(r"\([^()]*\)")
# The pieces of one place, between commas or spaced dashes, as in `Austin, TX` or `India - Bengaluru`.
PLACE_PIECE = re.compile(r",|\s+[-–—]\s+")
_COMMA = re.compile(",")
_OR = re.compile(r"\s+or\s+", re.I)
# The parts of a title, between spaced dashes, pipes, or parentheses, as in `Data Engineer - Remote, Latin America`.
_TITLE_PART = re.compile(r"(\s+[-–—|]\s+|[()])")
# A word joining one title part to the last, as in `Mexico (Hybrid) or India (Hybrid)`.
_TITLE_JOINER = re.compile(r"^(?:(?:\b(?:or|and)\b|[&/,+])\s*)+|(?:\s*(?:\b(?:or|and)\b|[&/,+]))+$", re.I)
# Titles are short. The cap bounds the work on a malformed one.
TITLE_CHARS = 300
# Words that take places out of an area, as in `LATAM (excluding Brazil)`.
_EXCLUSION = re.compile(r"\b(?:not|no|non|ex|excl|except|excluding|outside)\b", re.I)
# The words that join the places of a list of regions and countries, as in `NAMER and LatAm` or `US or Canada`. Only a
# lowercase `or` joins, since `OR` is Oregon.
_AREA_LIST = re.compile(r"/|&|\+|\band\b|(?-i:\bor\b)", re.I)
# Labels, compared by their letters, that a board or the collector fills in when a posting names no place.
_NO_PLACE = frozenset({"na", "none", "tbd", "tba", "unspecified", "notspecified", "notdisclosed", "unavailable",
                       "multiplelocations", "variouslocations", "nationwide", "fromjobrequisition"})
# A label made only of these words or of an initialism such as `G&A` or `R&D` names a business function, not a place:
# some boards list departments such as `Clinical Development` or `Quality` beside the job's real locations.
_FUNCTION_WORDS = frozenset({
    "administration", "administrative", "affairs", "and", "business", "clinical", "commercial", "compliance",
    "development", "digital", "drug", "engineering", "finance", "financial", "general", "human", "legal",
    "manufacturing", "marketing", "medical", "operations", "people", "quality", "regulatory", "research", "resources",
    "sales", "services", "strategy", "supply", "chain", "support", "technical", "technology"})
_FUNCTION_WORD = re.compile(r"[a-z]{1,3}&[a-z]{1,3}|[a-z]+")
# One period, such as `1 YEAR`, `per-month-salary` or `HOURLY`. A multiple, such as Ashby's `2 WEEK`, is no period.
_PERIOD = re.compile(r"(?:1\s+|per[\s_-]+)?(year|annual|month|week|day|dai|hour)(?:ly)?(?:[\s_-]+(?:salary|wage))?",
                     re.I)
# An explicit list of types, such as `Full Time / Contractor`.
_LIST_SEPARATOR = re.compile(r"[,/;|&]|\b(?:and|or)\b", re.I)
_PERIODS = {"year": "annual", "annual": "annual", "month": "monthly", "week": "weekly", "day": "daily",
            "dai": "daily", "hour": "hourly"}


class Malformed(ValueError):
    """A field the mapping reads holds a value of the wrong shape."""


class Unattributed(ValueError):
    """The board publishes the fact in a form the mapping cannot attribute, so the description states it."""


def mode_term(value):
    """A mode field's value: a term boards use for one mode, else the one mode its words name (`Hybrid Position`).
    A value naming several modes (`Hybrid/Remote`) or none names no mode."""
    letters = re.sub(r"[\W\d_]", "", value.casefold())
    if letters in _MODE_TERMS:
        return _MODE_TERMS[letters]
    modes = {_MODE_TERMS[re.sub(r"[\W\d_]", "", word.casefold())] for word in _MODE_ANYWHERE.findall(value)}
    return modes.pop() if len(modes) == 1 else None


def claim(value, cites):
    """One board claim, the only way a mapping makes one. A claim built from several fields names each in its ref
    and quotes each, in order. A cite with no ref or no quote is dropped, and a claim left with no cite at all is
    Malformed, so no claim reaches PostingFacts without a citation."""
    cites = list(dict.fromkeys((ref, quote) for ref, quote in cites
                               if isinstance(ref, str) and isinstance(quote, str) and ref.strip() and quote.strip()))
    if not cites:
        raise Malformed("claim without a citation")
    return {"value": value, "source": "board_field", "ref": ", ".join(ref for ref, _ in cites),
            "quote": "\n".join(quote for _, quote in cites)}


# Field access. A field that is absent reads as nothing. A field of the wrong shape fails the fact that reads it.


def child(container, key, kind=dict):
    value = container.get(key)
    if value is None or value == "":
        return kind()
    if not isinstance(value, kind) or isinstance(value, bool):
        raise Malformed(key)
    return value


def records(container, key, kind=dict):
    """The entries of a list field of one shape. Every entry must have it."""
    for path, item in items(container, key):
        if not isinstance(item, kind) or isinstance(item, bool):
            raise Malformed(path)
        yield path, item


def items(container, key):
    """A list field, where a single object stands for a list of one, as schema.org allows."""
    value = container.get(key)
    if value is None or value == "":
        return []
    if isinstance(value, dict):
        return [(key, value)]
    if not isinstance(value, list):
        raise Malformed(key)
    return [(f"{key}[{index}]", item) for index, item in enumerate(value)]


def text(container, key):
    value = container.get(key)
    if value is None:
        return ""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise Malformed(key)
    return plain(value)


def flag(container, key):
    value = container.get(key)
    if value is not None and not isinstance(value, bool):
        raise Malformed(key)
    return value is True


def code(country):
    """A country given as a code or a name, as boards publish it."""
    if not isinstance(country, str):
        return None
    return country.upper() if country.upper() in COUNTRIES["names"] else country_named(country)


def country_named(name):
    """A country given by its name, or by its three-letter code as a whole place, in capitals as in `CZE - Remote`."""
    return country_data.country_named(name) or COUNTRIES["alpha3"].get(name.strip())


def nation(name):
    """The country a name can stand for, also where it is a US state's too."""
    return country_code(name, allow_iso_code=False)


# Work options


@dataclass(frozen=True)
class Mode:
    mode: str | None
    ref: str
    quote: str


def mode(ref, value, fallback=None):
    """The mode a field states. An absent field states none, and so does a placeholder such as Lever's `unspecified`.
    A non-text value fails the fact. An unfamiliar term leaves only the arrangement open.
    A fallback, such as a remote flag, stands in for an absent or unread field."""
    if value is None or value == "" or isinstance(value, str) and re.sub(r"[^a-z]", "", value.casefold()) in _NO_PLACE:
        return fallback
    if not isinstance(value, str):
        raise Malformed(ref)
    term = mode_term(value)
    return Mode(term, ref, plain(value)) if term else fallback or Mode(None, ref, plain(value))


def flagged(container, key, term, prefix=""):
    return Mode(term, prefix + key, "true") if flag(container, key) else None


@dataclass(frozen=True)
class Place:
    """One location as published, with the fields that state it and the country the board gives for it separately."""
    label: str
    cites: tuple[tuple[str, str], ...]
    country: str | None = None
    # The field the country came from, which every claim the country shapes cites.
    country_field: tuple[str, str] | None = None
    # The location's own mode field, when the board gives one per location.
    mode: Mode | None = None


def first(*fields):
    """The first of several raw fields, each with its ref, that holds a value."""
    return next((field for field in fields if field[1] not in (None, "")), None)


def country_of_field(field):
    """The country a raw field with its ref states, and that field as cited, or nothing for a value that is no country."""
    ref, value = field or ("", None)
    return (code(value), (ref, plain(value))) if code(value) else (None, None)


def place(ref, label, country=None, mode_field=None):
    """`country` is a raw field with its ref."""
    return Place(plain(label), ((ref, plain(label)),), *country_of_field(country), mode_field) if plain(label) else None


def composed(*parts, country=None, mode_field=None):
    """A location the board publishes only as separate fields, such as a city, a region, and a country. Each part is
    a raw field with its ref, and the location cites every part it joins. `country` is a raw field with its ref."""
    # A part the board fills in for no value, such as iCIMS's `UNAVAILABLE` region, is no part of the place.
    fields = [(ref, plain(value)) for ref, value in parts if isinstance(value, str) and plain(value)
              and not no_place(plain(value))]
    label = ", ".join(dict.fromkeys(value for _, value in fields))
    return Place(label, tuple(fields), *country_of_field(country), mode_field) if label else None


@dataclass
class Entry:
    mode: str | None
    where: list[str]
    cites: list[tuple[str, str]]
    # An entry that names no place, such as a bare Remote.
    bare: bool = False
    areas: list[str] = field(default_factory=list)
    sites: list[str] = field(default_factory=list)
    # The countries its worksites are in, when the label or the board says.
    reached: list[str] = field(default_factory=list)
    # A place whose country neither the label nor the board states.
    unplaced: bool = False
    # A place that names another country than the board's one country field, which then holds for no place.
    disputed: bool = False
    # A place only the names among its words put in a country (see scanned_country).
    scanned: bool = False
    # A place listed under a mode field no term reads, as Workday's `Flexible`: any mode, remote too, may be meant.
    unread_mode: bool = False


def trimmed(value):
    return _TRIMMED.match(value)["core"] or ""


def board_label(part):
    """A country prefix can place a remote locality. Keep conflicting places for the full reader."""
    prefix, _, rest = part.partition(" - ")
    scope = COUNTRIES["alpha3"].get(prefix)
    if scope and (match := _MODE_FIRST.match(rest)) and mode_term(match["mode"]) == "remote":
        detail = trimmed(rest[match.end():])
        if detail and not names_mode(detail) and not _EXCLUSION.search(detail):
            areas, _, reached, _ = located(detail, None)
            if subdivision_country(detail) == scope or not set(areas or reached or scanned_country(detail)) - {scope}:
                return ["remote"], prefix
    return label_part(part)


def label_parts(label):
    """The parts of a label. An `or`, then a comma, separates parts too when each piece names its own mode, as in
    `Remote, US or Remote, Ontario, Canada` and `LATAM (Remote), US (Remote)`, though not in a place such as
    `Austin, TX`. A list inside brackets names one part per place, each under the text around the brackets, so
    `Remote (Austin, TX; Toronto, ON)` reads as `Austin, TX, Remote` and `Toronto, ON, Remote`."""
    for part in filter(str.strip, _entries(label)):
        for side in own_mode_pieces(part, _OR):
            yield from map(board_label, own_mode_pieces(side, _COMMA))


def _entries(label):
    """The entries of a label, split at separators outside brackets, with a bracketed list spread over its places."""
    hidden = _BRACKETS.sub(lambda brackets: brackets[0].replace(";", "\0").replace("|", "\1").replace("•", "\2")
                           .replace("\n", "\3"), label)
    for entry in _ENTRY_SEPARATOR.split(hidden):
        entry = entry.translate({0: ";", 1: "|", 2: "•", 3: "\n"})
        listed = next((brackets for brackets in _BRACKETS.finditer(entry) if _ENTRY_SEPARATOR.search(brackets[0])), None)
        if listed is None:
            yield entry
            continue
        around = " ".join(f"{entry[:listed.start()]} {entry[listed.end():]}".split()).replace(" ,", ",").strip(" ,-–—")
        for place in filter(str.strip, _ENTRY_SEPARATOR.split(listed[0][1:-1])):
            yield f"{place.strip()}, {around}" if around else place


def own_mode_pieces(text, separator):
    """`text` split at `separator` when every piece names its own mode and a place in a known country or region, else
    `text` whole, so `Remote - Europe or Remote America` stays one unplaced entry instead of a European one."""
    pieces = [piece.strip() for piece in separator.split(text)]
    return pieces if len(pieces) > 1 and all(modes and where and any(located(where, None)[::2])
                                             for modes, where in map(board_label, pieces)) else [text.strip()]


def label_part(part):
    """The modes a label part names before or after its place, such as both in `Remote/Hybrid`, and the place."""
    modes, core = [], trimmed(part)
    # A part names each mode at most once, which bounds the work on a long label.
    for _ in WORK_ARRANGEMENTS:
        if match := _MODE_FIRST.match(core):
            rest = core[match.end():]
        elif match := _MODE_LAST.search(core):
            rest = core[:match.start()]
        else:
            break
        modes.append(mode_term(match["mode"]))
        core = trimmed(rest)
    where = core if modes else part
    return modes, "" if no_place(where) else where


def names_mode(text):
    """Whether a label names a work mode in any of the words boards use, as `Homeworker - UK` or `100% Remote` do."""
    return bool(_MODE_ANYWHERE.search(text))


def no_place(where):
    """Whether a label's place is a placeholder such as `TBD` or a business function such as `G&A`. Places joined by
    `&`, such as `US&UK`, stay a place."""
    words = _FUNCTION_WORD.findall(where.casefold())
    # A list of placeholders, as iCIMS's `UNAVAILABLE, UNAVAILABLE, UNAVAILABLE`, is one too.
    return all(re.sub(r"[^a-z]", "", piece.casefold()) in _NO_PLACE for piece in where.split(",")) or bool(words) and all(
        word in _FUNCTION_WORDS or "&" in word and not all(map(area, word.upper().split("&"))) for word in words
    ) and not re.search(r"\d", where)


def area(piece):
    """The countries a region or a country names, or None."""
    return country_data.region(piece) or ([found] if (found := code(piece)) else None)


def outside_region(name, countries):
    """Whether `name` is a world region that holds none of `countries`, as `Latin America` holds no US."""
    region = country_data.region(name)
    return bool(region and countries and not set(countries) & set(region))


def located(where, country):
    """What a place says: its hiring area when it is country-level, else its worksite and the countries that
    worksite is in. A label that is only the board's own country, even as a code, is the country, and a label that
    names another country than the board's is a worksite, such as `Georgia` in the United States. A region, or a list
    of countries and regions such as `LATAM, US` or `US/Canada`, is a hiring area of all their countries. The last value tells
    whether the board's country shaped the answer."""
    # `Only` and `within` restate the place, as in `Remote - United States Only` and `Remote (within Germany)`.
    head, _, last = where.rpartition(" ")
    if last.casefold() == "only" and head.rstrip(" -–—,;:/|"):
        where = head.rstrip(" -–—,;:/|")
    where = re.sub(r"^within\s+", "", where, flags=re.I)
    if where.casefold() in _ANYWHERE:
        return ["anywhere"], None, [], False
    pieces = [piece.strip() for piece in where.split(",")]
    # A comma piece that names one place as a whole, such as `Trinidad and Tobago`, is not split further. A joining
    # word after a comma, as in `US, Canada, & Latin America`, leaves an empty part.
    split = [[piece] if area(piece) else _AREA_LIST.split(piece) for piece in pieces]
    listed = [part.strip() for parts in split for part in parts if part.strip()]
    areas = [area(piece) for piece in listed]
    joined = any(len(parts) > 1 for parts in split)
    # Every piece must be a region or a country: beside a region, with a joining word, as in `United States, Canada, &
    # Brazil`, or as country names, as in `Canada, United States`; a region beside a city, as in `LATAM, São Paulo`, is
    # a worksite. Codes are left out of the names, since `LA, CA, US` is Los Angeles, not Laos and Canada, and so are
    # names that are also US states, since `Georgia, US` is one place.
    if all(areas) and (any(country_data.region(piece) for piece in listed) or joined
                       or len({country_named(piece) for piece in listed} - {None}) == len(listed) > 1):
        return [country_ for area in areas for country_ in area], None, [], False
    # A whole place that is a country code names that country, as a city name names its own, unless the code is a US
    # state or Canadian province, as `CA` is.
    lone = where if where in COUNTRIES["names"] and not subdivision_country(where) else None
    named = country_named(where) or lone or (country if code(where) == country else None)
    if named and (not country or named == country):
        return [named], None, [], bool(country)
    # A spaced dash narrows a place as a comma does, but never lists one: `LATAM - Argentina` is in Argentina.
    pieces = [piece.strip() for piece in PLACE_PIECE.split(where)]
    reached = [country] if country else place_country(pieces)
    # A place whose parts disagree, such as `Austin, Latin America, US`, is in no known country.
    if any(outside_region(piece, reached) for piece in pieces):
        reached = []
    return [], where if not country or country in {code(piece) for piece in pieces} else f"{where}, {country}", reached, \
        bool(country)


def qualifier(name):
    """The countries a name can qualify a city with: a country by name or code, or a US state or Canadian province."""
    return list(dict.fromkeys(country for country in (nation(name), subdivision_country(name),
                                                      name if name in COUNTRIES["names"] else None,
                                                      country_named(name)) if country))


def known(name):
    return folded(name) in CITY_COUNTRIES or bool(qualifier(name))


def unjoined(piece):
    """A piece no name reads, split where it joins names without commas: before a qualifier in brackets, as
    `Stavanger (Norway)`, at hyphens, as `United States-Missouri-Kansas City` and `TX-Houston`, then before trailing
    qualifiers, as `Dallas TX USA` and `Toronto Canada`."""
    if known(piece):
        return [piece]
    if (inside := re.fullmatch(r"(?P<head>[^()]+?)\s*\((?P<qualifier>[^()]+)\)", piece)) and qualifier(inside["qualifier"]):
        return [*unjoined(inside["head"]), inside["qualifier"].strip()]
    parts = [part.strip() for part in piece.split("-")]
    # A hyphenated name, such as `Vitoria-Gasteiz`, `Palau-solità` or `AI-Native`, stays whole: the parts must each be
    # capitalized, begin or end with a qualifier, and name a city or be only qualifiers.
    if not (all(part[:1].isupper() or part[:1].isdigit() for part in parts)
            and (qualifier(parts[0]) or qualifier(parts[-1]))
            and (any(folded(part) in CITY_COUNTRIES for part in parts) or all(map(qualifier, parts)))):
        parts = [piece]
    found = []
    for part in parts:
        words = part.split()
        head = next((index for index in range(len(words) - 1, 0, -1)
                     if known(" ".join(words[:index])) and all(map(qualifier, words[index:]))), None)
        found += [" ".join(words[:head]), *words[head:]] if head else [part]
    return found


def place_country(pieces):
    """The countries of a place no board field places. The pieces that name countries give them, as in `Brazil,
    Colombia`, except a US state or Canadian province the place is in, as `Georgia` is in `Atlanta, Georgia`.
    Otherwise the last piece after the city that names a US state, a Canadian province, or a country code decides, as
    in `Austin, TX`, `Cambridge, MA USA`, or `São Paulo, BR`, else the most populous city of its name, as for
    `Chicago`."""
    pieces = [part for piece in pieces for part in unjoined(piece)]
    # The city comes first, unless the place leads with its country, state or province, as `Georgia - Atlanta` and
    # `US-TX-San Antonio` do. Then it is the first other piece that names a city, else the first other piece.
    rest = [index for index, piece in enumerate(pieces) if not qualifier(piece)] if qualifier(pieces[0]) else [0]
    city = next((index for index in rest if folded(pieces[index]) in CITY_COUNTRIES), rest[0] if rest else 0)
    others = pieces[:city] + pieces[city + 1:]
    # The countries with a city of this name, most populous first.
    cities = CITY_COUNTRIES.get(folded(pieces[city]), [])
    # A name that is also a US state, as Georgia is, says which only through a city of the place, as `Tbilisi` or
    # `Atlanta` does. Without one the place is in no known country.
    both = [piece for piece in pieces if nation(piece) and subdivision_country(piece)]
    if any(not {nation(piece), subdivision_country(piece)} & {*cities} for piece in both):
        return []
    # A country named before a state or province is a city, as in `Lebanon, NH`.
    qualified = any(subdivision_country(piece) and not nation(piece) for piece in others)
    countries = [] if qualified else [country for piece in pieces if (country := nation(piece))
                                      and (not subdivision_country(piece) or country in cities)]
    if countries:
        return list(dict.fromkeys(countries))
    for piece in reversed(others):
        # A piece can hold a state and a country, so its words are read too, the last first.
        for name in [piece, *reversed(piece.split())]:
            # A full name or a US or Canadian state names its country. A bare country code can also be another
            # country's state, as `MG` in `Belo Horizonte, MG` is.
            spelled = [country for country in (nation(name), subdivision_country(name)) if country]
            found = qualifier(name)
            if not found:
                continue
            # The country that has a city of this name decides, else a qualifier that can name only one country, as
            # `NY` in `Liverpool, NY` does, else the city's own country, as for `Recife, PE`.
            listed = [country for country in found if country in cities]
            if listed:
                return [min(listed, key=cities.index)]
            return found if found == spelled[:1] else (cities or found)[:1]
    # A state or province named alone is in its country, even where a city shares its name, as `Ontario` does.
    state = len(pieces) == 1 and len(pieces[0]) > 2 and not nation(pieces[0]) and subdivision_country(pieces[0])
    return [state] if state else cities[:1]


# The words of a label, split at anything but letters, as in `PL_Krakow_Office` or `1401-G-India: ... Noida`.
_WORD = re.compile(r"[^\W\d_]+")
# The most words a name of a country, state or city spans, as `New York City` or `Bosnia and Herzegovina`.
_NAME_WORDS = 4
# Words that name a facility rather than a place, beside a city in a label such as `Bangalore Office`.
_FACILITY_WORDS = frozenset({"office", "offices", "hub", "campus", "area", "metro", "downtown", "city", "center",
                             "centre", "hq", "headquarters", "head", "site", "branch", "region", "greater", "corporate",
                             "support", "general", "main", "plant", "building", "tower", "park", "remote"})


def _leaves_city(word, country, *, lone):
    """Whether a word beside a city leaves the city's country standing. A word already read does. A short capitalized
    one, as `NSW` or `SHS`, does unless it is a code of another country, as `US` in `US_Paris_Office`, that is no state
    of the city's own. Any other word does beside a longer name, as `New York City`, but beside a lone one only when it
    is a facility word, as `Office`."""
    if not word:
        return True
    if word.isupper() and len(word) <= 4:
        named = country_code(word) or COUNTRIES["alpha3"].get(word)
        return not named or named == country or subdivision_country(word) == country
    return not lone or word.casefold() in _FACILITY_WORDS


def scanned_country(where):
    """The country of a label no piece reads, from the names found among its words: a country's name, its
    three-letter code as a piece's first or last word (as `PHL-Taguig City-CitiPlaza`), or a US state's or
    Canadian province's name decides, else the city names do, as `Bangalore Office` or `NSW - SHS 2 Holt Street Surry
    Hills`. One word stands for a city only when a city of 100,000 people or more has that name, since a smaller
    town's name is often an ordinary word, and only when the rest of its piece is a facility word or a code, since
    beside another name it may be a street, as `Lima` in São Paulo's `Faria Lima`. Names that point to different
    countries, or a region outside the one found, leave the place unplaced."""
    stated, cities, either = set(), set(), set()
    for piece in PLACE_PIECE.split(where):
        words, start, named = _WORD.findall(piece), 0, []
        while start < len(words):
            for size in range(min(_NAME_WORDS, len(words) - start), 0, -1):
                name = " ".join(words[start:start + size])
                key = folded(name)
                alpha3 = (size == 1 and name.isupper() and start in (0, len(words) - 1)
                          and COUNTRIES["alpha3"].get(name))
                if key in STATE_NAMES:
                    # A name that is a country and a US state, as Georgia, places the label only beside another name
                    # of one of the two.
                    either.update({country_code(name), subdivision_country(key)})
                elif found := country_named(name) if len(key) > 3 else alpha3:
                    stated.add(found)
                elif len(key) > 3 and (state := subdivision_country(key)):
                    stated.add(state)
                elif key in CITY_COUNTRIES and size > 1:
                    named.append((None, CITY_COUNTRIES[key][0]))
                elif key in MAJOR_CITIES and key in CITY_COUNTRIES and key not in _FACILITY_WORDS:
                    named.append((start, CITY_COUNTRIES[key][0]))
                else:
                    continue
                words[start:start + size] = [""] * size  # Read: no longer another word beside a lone city.
                start += size
                break
            else:
                start += 1
        cities.update(country for at, country in named if all(
            _leaves_city(word, country, lone=at is not None) for index, word in enumerate(words) if index != at))
    found = list(stated or cities)
    # A piece that is a region outside the country, as in `Austin, Latin America, US`, disputes it.
    if len(found) != 1 or either and not set(found) <= either or any(
            outside_region(piece.strip(), found) for piece in PLACE_PIECE.split(where)):
        return []
    return found


def entries(location, labelled):
    """The entries one location field holds. Mode words in labels count only when no field states a mode."""
    parts = list(label_parts(location.label))
    cite = list(location.cites)
    placeless = [mode for modes, where in parts if not where for mode in modes]
    groups = {}
    if location.mode and location.mode.mode:
        # The location's own mode field wins over words in its label.
        wheres = [where for _, where in parts if where]
        found = [Entry(location.mode.mode, wheres, [(location.mode.ref, location.mode.quote), *cite], bare=not wheres)]
    else:
        # Hybrid and on-site work happens at the label's places. A bare Remote entry names no place.
        shared = next((mode for mode in placeless if mode != "remote"), None)
        for modes, where in parts:
            for mode in ((modes or [shared]) if labelled else [None]) if where else ():
                groups.setdefault(mode, []).append(where)
        found = [Entry(mode, wheres, cite) for mode, wheres in groups.items()]
        if "remote" in placeless:
            found.insert(0, Entry("remote" if labelled else None, [], cite, bare=True))
        if shared and labelled and not groups:
            # A label that names only a mode, such as `Hybrid`, states that mode at no named place.
            found.append(Entry(shared, [], cite))
    # A board's one country field, as Lever's, cannot say which place it is for, so a place that names
    # another country disputes it: `San Francisco, CA; Toronto, ON, Canada` with `US` puts no place in a known country.
    # A region that holds that country, as `Latam` with `AR`, agrees with it and keeps its area.
    for entry in found:
        entry.unread_mode = entry.mode is None and location.mode is not None
        for where in entry.where:
            if names_mode(where):
                entry.sites.append(where)
                entry.unplaced = True
                continue
            # A piece that is the board's own country, even as a code, agrees with it: `DE` in `München, DE` is Germany
            # there, not Delaware.
            if location.country and location.country not in {code(piece.strip()) for piece in PLACE_PIECE.split(where)}:
                own, _, own_reached, _ = located(where, None)
                if {*own, *own_reached} - {"anywhere", location.country} and location.country not in own:
                    entry.sites.append(where)
                    entry.disputed = True
                    continue
            areas, site, reached, grounded = located(where, location.country)
            if not (areas or reached) and (reached := scanned_country(where)):
                entry.scanned = True
            entry.areas += areas
            entry.sites += [site] if site else []
            entry.reached += reached
            entry.unplaced = entry.unplaced or not (areas or reached)
            if grounded:
                entry.cites = [*entry.cites, location.country_field]
    return found


# Prefer the longest name, so New Jersey cannot turn into Jersey. Use the same place vocabulary as
# the country reader. These words alone never establish a hiring area.
_LABEL_PLACES = word_pattern((*country_data.COUNTRY_CODES_BY_NAME, *COUNTRIES["names"],
                              *country_data.REGIONS, *country_data.SUBDIVISION_COUNTRIES))


def label_places(entries_, quote):
    """Only a complete group of sites can propose a restriction. A conflict, a bare remote alternative
    or a partly placed list stays open. A compound label can name a country without saying who may work there."""
    if len(quote) > 3000 or any(e.bare or e.areas or e.disputed for e in entries_):
        return []
    # An office and a remote alternative in the same label have different scopes. The office's
    # geography cannot answer where the remote alternative hires.
    if any(mode_term(word) != "remote" for word in _MODE_ANYWHERE.findall(quote)):
        return []

    def names(text):
        return [word for word in _LABEL_PLACES.findall(text) if len(word) > 2 or word.isupper()]

    places = names(quote)
    if not places or len(places) > 100 or len(places) > 1 and any(map(country_data.region, places)):
        return []
    return places if all(names(site) for e in entries_ for site in e.sites) else []


def option(mode, entries_, cites=(), areas=None):
    # A remote option's place words, as `Remote/Boston/San Francisco`, may be where the team sits, not where it hires,
    # so the names among them do not place it: only another option's place is read that way.
    entries_ = [replace(entry, reached=[], unplaced=True) if mode == "remote" and entry.scanned else entry
                for entry in entries_]
    hiring = [area for entry in entries_ for area in entry.areas] + list(areas or ())
    reached = [country for entry in entries_ for country in entry.reached]
    # An option that states a hiring area is hirable in every country it names a worksite in, too. An option listed
    # only at places in known countries, such as `Remote - Mexico City` or `Pune, India`, hires in those countries.
    if hiring or reached and not any(entry.bare or entry.unplaced for entry in entries_):
        hiring += reached
    sites = [site for entry in entries_ for site in entry.sites]
    # The countries come from each worksite's own label or board country field, never from another place listed beside
    # it: `Canada | San Francisco, CA` leaves San Francisco unplaced.
    placed = sites and not any(entry.unplaced for entry in entries_)
    # A separately labelled remote alternative may add a country. A worksite beside a
    # posting-wide remote field does not override the countries the posting explicitly offers.
    if "anywhere" not in hiring and any(entry.mode == "remote" and entry.unplaced for entry in entries_):
        hiring = []
    if any(entry.disputed for entry in entries_):
        hiring, placed = [], False
    result = claim({"mode": mode, "hiring_area": "anywhere" if "anywhere" in hiring else list(dict.fromkeys(hiring)) or None,
                    "worksites": list(dict.fromkeys(sites)),
                    "worksite_countries": list(dict.fromkeys(reached)) if placed else None,
                    "mode_unread": any(entry.unread_mode for entry in entries_)},
                   [*cites, *(cite for entry in entries_ for cite in entry.cites)])
    if mode in (None, "remote") and sites and any(entry.unplaced or entry.scanned for entry in entries_):
        result["value"]["label_places"] = label_places(entries_, result["quote"])
    return result


def by_mode(found):
    """One option per mode. Locations listed in separate fields are alternatives of one option, not sources that
    disagree."""
    groups = {}
    for entry in found:
        groups.setdefault(entry.mode, []).append(entry)
    return [option(mode, group) for mode, group in groups.items()]


def work_options(places, modes=(), applicants=None):
    """Compose the work options from posting-wide mode fields, location fields, and applicant-location fields.

    `applicants` holds the cited applicant-location fields and the countries they resolve to, or None when any of
    them names a place that is not a country. A location list that holds a Remote entry with no place, or an
    applicant-location field, leaves the other locations out of the remote option's hiring area.
    """
    places = [location for location in places if location]
    # An unfamiliar arrangement leaves the geography of the posting intact.
    unread = any(item and item.mode is None for item in modes)
    modes = [item for item in modes if item and item.mode]
    found = [entry for location in places for entry in entries(location, not modes and not applicants)]
    for entry in found:
        if entry.mode is None and unread:
            entry.unread_mode = True
    if not modes and not applicants:
        return by_mode(found)
    remote_area = applicants is not None or any(entry.bare for entry in found)
    sited = [entry for entry in found if not entry.bare]
    claims, attached = [], False
    if applicants and not any(item.mode == "remote" for item in modes):
        modes.insert(0, None)
    for item in modes:
        cites = [(item.ref, item.quote)] if item else []
        if item is None or (item.mode == "remote" and remote_area):
            cited, areas = applicants or ([], None)
            claims.append(option("remote", [entry for entry in found if entry.bare], [*cites, *cited], areas))
        else:
            claims.append(option(item.mode, sited, cites))
            attached = True
    # A place whose label names a mode no field states, as a secondary `Remote - Canada` beside a Hybrid workplace
    # type, is another option of its own.
    stated = {item.mode for item in modes if item}
    other = [entry for location in places for entry in entries(location, True)
             if entry.mode and entry.mode not in stated and (entry.where or entry.bare)]
    return claims + ([] if attached else by_mode(sited)) + by_mode(other)


# Other facts


def employment(ref, value):
    """Each type a label names. An explicit list is split on its delimiters and each part is read as a whole label.
    A list with a part that no type names could hold another option, so it fails the fact."""
    if value is None or value == "":
        return []
    if not isinstance(value, str):
        raise Malformed(ref)
    label = plain(value)
    parts = [label] if employment_terms(label) else [part for part in map(plain, _LIST_SEPARATOR.split(label)) if part]
    found = [employment_terms(part) for part in parts]
    if any(found) and not all(found):
        raise Malformed(ref)
    return [claim(term, [(ref, label)]) for term in dict.fromkeys(term for terms in found for term in terms)]


def source(record, key, prefix=""):
    """A raw field with the ref that names it."""
    return (f"{prefix}.{key}" if prefix else key), record.get(key)


def word(field):
    ref, value = field or ("", None)
    if value is None or value == "":
        return ""
    if not isinstance(value, str):
        raise Malformed(ref)
    return value.strip()


def amount(field):
    ref, value = field
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise Malformed(ref)
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        raise Malformed(ref) from None
    return number if number.is_finite() and 0 < number < 10**12 else None


def pay(low, high, currency, period=None, market=None, *, scale=1):
    """One published range, when it has a currency and an amount. Each argument is a raw field with its ref, and the
    claim cites every field it used, quoted as published. A range for a named market that is not a country leaves the
    posting's whole pay to the description, because the ranges that remain would not be all of it."""
    amounts = [amount(field) for field in (low, high)]
    minimum, maximum = (number / scale if number else None for number in amounts)
    currency_code = word(currency).upper()
    match = _PERIOD.fullmatch(word(period))
    market_label = plain(word(market))
    # A market is a place label, such as `Remote (United States)`.
    if market_label and not (countries := code(label_part(market_label)[1])):
        raise Unattributed(market[0])
    if not re.fullmatch(r"[A-Z]{3}", currency_code) or not (minimum or maximum) or (minimum and maximum and minimum > maximum):
        return []
    used = [field for field, number in ((low, minimum), (high, maximum)) if number]
    used += [currency, *([period] if match else []), *([market] if market_label else [])]
    return [claim({"minimum": minimum, "maximum": maximum, "currency": currency_code,
                   "period": _PERIODS[match[1].casefold()] if match else None,
                   "market": [countries] if market_label else None},
                  [(ref, value if isinstance(value, str) else json.dumps(value)) for ref, value in used])]


def language(ref, value):
    tag = value.strip().casefold() if isinstance(value, str) else ""
    return [claim(tag, [(ref, value)])] if re.fullmatch(r"[a-z]{2}(?:-[a-z]{2})?", tag) else []


# One mapping per board kind: the facts its payload can state, each read by one function.


def ashby_address(item):
    address = item.get("address")
    if not isinstance(address, dict):
        return {}
    postal = address.get("postalAddress")
    return postal if isinstance(postal, dict) else address


def ashby_country(item, secondary):
    """The country of an address as a raw field with its ref, from the item at `secondary`, or the posting at -1."""
    postal = ashby_address(item)
    path = "address" if postal is item.get("address") else "address.postalAddress"
    return source(postal, "addressCountry", f"secondaryLocations[{secondary}].{path}" if secondary >= 0 else path)


def ashby(raw):
    def locations():
        for index, item in enumerate([raw, *(child(raw, "secondaryLocations", list))]):
            if not isinstance(item, dict):
                raise Malformed("secondaryLocations")
            ref = "location" if index == 0 else f"secondaryLocations[{index - 1}].location"
            yield place(ref, text(item, "location"), ashby_country(item, index - 1))

    def compensation():
        found = []
        for tier_path, tier in records(child(raw, "compensation"), "compensationTiers"):
            tier_path = f"compensation.{tier_path}"
            for part_path, part in records(tier, "components"):
                if part.get("compensationType") == "Salary":
                    prefix = f"{tier_path}.{part_path}"
                    found += pay(source(part, "minValue", prefix), source(part, "maxValue", prefix),
                                 source(part, "currencyCode", prefix), source(part, "interval", prefix),
                                 source(tier, "title", tier_path))
        return found

    return {
        "work_options": lambda: work_options(locations(), [mode("workplaceType", raw.get("workplaceType"),
                                                                flagged(raw, "isRemote", "remote"))]),
        "employment_types": lambda: employment("employmentType", raw.get("employmentType")),
        "pay": compensation,
    }


def lever(raw):
    categories = lambda: child(raw, "categories")

    def locations():
        primary = text(categories(), "location")
        yield place("categories.location", primary, source(raw, "country"))
        for path, label in records(categories(), "allLocations", str):
            if plain(label) != primary:
                yield place(f"categories.{path}", label)

    def salary():
        terms = child(raw, "salaryRange")
        return pay(*(source(terms, key, "salaryRange") for key in ("min", "max", "currency", "interval")))

    return {
        "work_options": lambda: work_options(locations(), [mode("workplaceType", raw.get("workplaceType"))]),
        "employment_types": lambda: employment("categories.commitment", categories().get("commitment")),
        "pay": salary,
    }


def multiple_locations(raw):
    location = raw.get("location")
    return isinstance(location, dict) and plain(location.get("name")).casefold() == "multiple locations"


_RESIDENCY = word_pattern(posting_facts.RESIDENCY_WORDS)


def greenhouse_offices(raw, description):
    """Use complete, job-specific offices only as a fallback. A place mentioned in prose can
    prevent this inference, never establish a hiring restriction on its own."""
    if not multiple_locations(raw) or not raw.get("offices"):
        return []
    if _RESIDENCY.search(description) or country_data.NAMED_AREA.search(description):
        return []
    sites = []
    for path, office in records(raw, "offices"):
        address = text(office, "location")
        if not address or not any(qualifier(piece.strip()) for piece in PLACE_PIECE.split(address)[1:]):
            return []
        sites.append(place(path + ".location", address))
    claims = work_options(sites)
    if len(claims) != 1 or not claims[0]["value"]["worksite_countries"] or claims[0]["value"]["mode"]:
        return []
    # The office list establishes where the sites are, not an attendance requirement.
    claims[0]["value"].update(mode_unread=True, hiring_area=None)
    return claims


def greenhouse(raw):
    def metadata(names):
        for path, item in records(raw, "metadata"):
            if plain(item.get("name")).casefold() in names:
                values = item.get("value") if isinstance(item.get("value"), list) else [item.get("value")]
                for position, value in enumerate(values):
                    yield f"{path}.value" + (f"[{position}]" if isinstance(item.get("value"), list) else ""), value

    def ranges():
        found = []
        for path, item in records(raw, "pay_input_ranges"):
            # The public range has no dependable period field.
            found += pay(source(item, "min_cents", path), source(item, "max_cents", path),
                         source(item, "currency_type", path), market=source(item, "title", path), scale=100)
        return found

    def options():
        label = text(child(raw, "location"), "name")
        return work_options([place("location.name", label)],
                            [mode(path, value) for path, value in metadata(MODE_FIELDS)])

    return {
        "work_options": options,
        "employment_types": lambda: [item for path, value in metadata(EMPLOYMENT_FIELDS)
                                     for item in employment(path, value)],
        "pay": ranges,
    }


def workable(raw):
    def locations():
        for path, item in records(raw, "locations"):
            yield composed(*(source(item, key, path) for key in ("city", "region", "country")),
                           country=first(source(item, "countryCode", path), source(item, "country", path)))

    return {"work_options": lambda: work_options(locations(), [mode("workplaceType", raw.get("workplaceType"),
                                                                    flagged(raw, "telecommuting", "remote"))])}


def workday_requisition_country(info):
    """The country Workday gives for the primary location, as its path in the info and its code and name."""
    requisition_location = info.get("jobRequisitionLocation")
    country = requisition_location.get("country") if isinstance(requisition_location, dict) else None
    path = "jobRequisitionLocation.country" if country else "country"
    country = country or info.get("country")
    return (path, country.get("alpha2Code"), country.get("descriptor")) if isinstance(country, dict) else (path, None, None)


# A Workday job URL names the primary location in the path before the job's slug, its spaces and commas as hyphens and
# a spaced dash as three, as in `/job/Madrid-Castellana-85/...` and `/job/MI---Work-from-home/...`.
_WORKDAY_URL_LOCATION = re.compile(r"/job/(?P<location>[^/]+)/[^/]+/?$")


def _named_or_mode(name):
    """A place or region name, or a mode word such as `Remote` or `Work from home` that work options read beside a
    place."""
    return (known(name) or country_data.region(name)
            or re.sub(r"[\W\d_]", "", name.casefold()) in _MODE_TERMS)


def _named(words, start, end, test=_named_or_mode):
    """The words from start to end as a name the test knows, spaced or, as in `Cluj-Napoca`, hyphenated."""
    return next((joined for joined in (" ".join(words[start:end]), "-".join(words[start:end])) if test(joined)), None)


def _url_places(words):
    """The places one part of a URL location names: the places it starts with, longest name first, else the last state
    or country after the city just before it when that is a city, else the part whole."""
    names, start = [], 0
    while start < len(words) and (end := next((end for end in range(len(words), start, -1)
                                               if _named(words, start, end)), None)):
        names.append(_named(words, start, end))
        start = end
    if not names and (state := next(((start, end) for end in range(len(words), 0, -1) for start in range(end)
                                     if _named(words, start, end, qualifier)), None)):
        is_city = lambda joined: folded(joined) in CITY_COUNTRIES
        city = next(filter(None, (_named(words, start, state[0], is_city) for start in range(state[0]))), None)
        names = [*filter(None, [city]), _named(words, *state, qualifier)]
    return names or [" ".join(words)]


def workday_url_place(url, country=None):
    """The location a Workday job URL names, its parts between spaced dashes. `Chicago-Accenture-Tower-Corp` is Chicago, as a
    building after the city drops; a street address, as `...-Madison-AL-35758`, is its city and state; and a part that
    names neither, such as `Work-from-home`, stays whole. `country` is the raw field with its ref that gives the
    posting's country."""
    # The path alone, as a query string can end in a job-shaped suffix too.
    found = isinstance(url, str) and _WORKDAY_URL_LOCATION.search(urllib.parse.urlsplit(url).path)
    if not found:
        return None
    # A decoded NUL, which Postgres cannot store, is no part of a name.
    written = urllib.parse.unquote(found["location"]).replace("\x00", "")
    pieces = [name for part in written.split("---") if (words := [word for word in part.split("-") if word])
              for name in _url_places(words)]
    return Place(", ".join(pieces), (("url", written),), *country_of_field(country)) if pieces else None


def workday_(raw, url=None):
    if "jobPostingInfo" not in raw and "place_labels" in raw:
        # Workspace jobs saved before the adapter kept Workday's payload hold only its labels and workplace (1,238 in
        # December 2026; every index version keeps the payload). Drop this branch when no such job is screened.
        return labels(raw)
    info = lambda: child(raw, "jobPostingInfo")

    def options():
        details = info()
        additional = child(details, "additionalLocations", list)
        remote_type = mode("jobPostingInfo.remoteType", details.get("remoteType"))
        ref, alpha2, descriptor = workday_requisition_country(details)
        # With other locations listed, the remote type describes the primary location only.
        country = first((f"jobPostingInfo.{ref}.alpha2Code", alpha2), (f"jobPostingInfo.{ref}.descriptor", descriptor))
        primary = place("jobPostingInfo.location", text(details, "location"), country,
                        remote_type if additional else None) or (None if additional else workday_url_place(url, country))
        others = [place(f"jobPostingInfo.{path}", label)
                  for path, label in records(details, "additionalLocations", str)]
        return work_options([primary, *others], [] if additional else [remote_type])

    return {"work_options": options,
            "employment_types": lambda: employment("jobPostingInfo.timeType", info().get("timeType"))}


def breezy(raw):
    def locations():
        for path, item in list(records(raw, "locations")) or records(raw, "location"):
            country = child(item, "country")
            ref, name = (path + ".name", text(item, "name")) if text(item, "name") else (
                path + ".country.name", text(country, "name"))
            yield place(ref, name, first(source(country, "id", path + ".country"),
                                         source(country, "name", path + ".country")),
                        flagged(item, "is_remote", "remote", path + "."))

    return {"work_options": lambda: work_options(locations())}


def labels(raw, skip=0):
    """The place labels and workplace an adapter saved with the posting, past the first `skip`."""
    return {"work_options": lambda: work_options([place(path, label) for path, label
                                                  in list(records(raw, "place_labels", str))[skip:]],
                                                 [mode("workplaceType", raw.get("workplaceType"))])}


def smartrecruiters(raw):
    def modes():
        location = child(raw, "location")
        # A role the board flags hybrid stays hybrid beside an employer-entered field that says `Home`. Otherwise
        # that field wins over the generic remote flag.
        if found := flagged(location, "hybrid", "hybrid", "location."):
            return [found]
        for path, item in records(raw, "customField"):
            if plain(item.get("fieldLabel")).casefold() in MODE_FIELDS:
                if found := mode(f"{path}.valueLabel", item.get("valueLabel")):
                    return [found]
        # As the adapter reads them: a location that is neither hybrid nor remote is on-site.
        return [flagged(location, "remote", "remote", "location.")
                or (Mode("onsite", "location.remote", "false") if location.get("remote") is False else None)]

    def location():
        details = child(raw, "location")
        if full := text(details, "fullLocation"):
            return place("location.fullLocation", full, source(details, "country", "location"))
        return composed(*(source(details, key, "location") for key in ("city", "region", "country")),
                        country=source(details, "country", "location"))

    def types():
        kind = child(raw, "typeOfEmployment")
        key = "label" if kind.get("label") else "id"
        return employment(f"typeOfEmployment.{key}", kind.get(key))

    return {"work_options": lambda: work_options([location()], modes()), "employment_types": types,
            "language": lambda: language("language.code", text(child(raw, "language"), "code"))}


def recruitee_(raw):
    def locations():
        for path, item in records(raw, "locations"):
            yield place(path + ".name", text(item, "name"),
                        first(source(item, "country_code", path), source(item, "country", path)))

    def salary():
        terms = child(raw, "salary")
        return pay(*(source(terms, key, "salary") for key in ("min", "max", "currency", "period")))

    return {
        "work_options": lambda: work_options(locations(), [flagged(raw, key, term) for key, term in
                                                           (("remote", "remote"), ("hybrid", "hybrid"),
                                                            ("on_site", "onsite"))]),
        "employment_types": lambda: employment("employment_type_code", raw.get("employment_type_code")),
        "pay": salary,
    }


def personio(raw):
    def offices():
        yield place("office", text(raw, "office"))
        for path, office in records(raw, "additionalOffices", str):
            yield place(path, office)

    def salary():
        terms = child(raw, "salaryInformation")
        return pay(*(source(terms, key, "salaryInformation") for key in ("min", "max", "currencyCode", "type")))

    return {
        "work_options": lambda: work_options(offices()),
        "employment_types": lambda: [*employment("employmentType", raw.get("employmentType")),
                                     *employment("timeType", raw.get("timeType"))],
        "pay": salary,
    }


def pinpoint_pay(raw):
    if raw.get("compensation_visible") is not True:
        return None
    return {key: raw[key] for key in ("compensation", "compensation_minimum", "compensation_maximum",
                                      "compensation_currency", "compensation_frequency") if raw.get(key) not in (None, "")}


def pinpoint_(raw):
    def salary():
        if not pinpoint_pay(raw):
            return []
        return pay(*(source(raw, key) for key in ("compensation_minimum", "compensation_maximum",
                                                  "compensation_currency", "compensation_frequency")))

    return {
        "work_options": lambda: work_options([place("location.name", text(child(raw, "location"), "name"))],
                                             [mode("workplace_type", raw.get("workplace_type"))]),
        "employment_types": lambda: employment("employment_type", raw.get("employment_type")),
        "pay": salary,
    }


BAMBOOHR_WORKPLACES = {"0": "OnSite", "1": "Remote", "2": "Hybrid"}


def bamboohr_location(raw):
    """Prefer the structured ATS address and fall back to the legacy city and state."""
    ats = raw.get("atsLocation") if isinstance(raw.get("atsLocation"), dict) else {}
    legacy = raw.get("location") if isinstance(raw.get("location"), dict) else {}
    source = ats if any(ats.get(key) for key in ("city", "state", "province", "country")) else legacy
    path = "atsLocation" if source is ats else "location"
    return path, source.get("city"), source.get("state") or source.get("province"), source.get("country") or source.get("addressCountry")


def bamboohr_(raw):
    def options():
        path, city, region, country = bamboohr_location(raw)
        location_type = text(raw, "locationType")
        workplace = BAMBOOHR_WORKPLACES.get(location_type)
        modes = [Mode(mode_term(workplace), "locationType", location_type)] if workplace else []
        # The older remote flag can disagree with the location type. Both fields are the board's, so both options stand.
        if not any(found.mode == "remote" for found in modes):
            modes.append(flagged(raw, "isRemote", "remote"))
        return work_options([composed((path, city), (path, region), (path, country), country=(path, country))], modes)

    return {"work_options": options,
            "employment_types": lambda: employment("employmentStatusLabel", raw.get("employmentStatusLabel"))}


def rippling_(raw):
    def locations():
        listed = list(records(raw, "locations"))
        for path, item in listed:
            yield place(path + ".name", text(item, "name"), first(source(item, "countryCode", path), source(item, "country", path)),
                        mode(path + ".workplaceType", item.get("workplaceType")))
        if not listed:
            for path, label in records(raw, "workLocations", str):
                yield place(path, label)

    def ranges():
        found = []
        for path, item in records(raw, "payRangeDetails"):
            found += pay(*(source(item, key, path) for key in ("rangeStart", "rangeEnd", "currency", "frequency",
                                                               "location")))
        return found

    return {"work_options": lambda: work_options(locations()),
            "employment_types": lambda: employment("employmentType", raw.get("employmentType")),
            "pay": ranges}


def oracle(raw):
    job = lambda: child(raw, "requisition")

    def locations():
        details = job()
        yield place("requisition.PrimaryLocation", text(details, "PrimaryLocation"),
                    source(details, "PrimaryLocationCountry", "requisition"))
        for path, item in records(details, "secondaryLocations"):
            yield place(f"requisition.{path}.Name", text(item, "Name"), source(item, "CountryCode", f"requisition.{path}"))

    return {"work_options": lambda: work_options(locations(), [mode("requisition.WorkplaceType",
                                                                    job().get("WorkplaceType"))]),
            "employment_types": lambda: employment("requisition.JobSchedule", job().get("JobSchedule"))}


def job_posting(raw, requirements=True):  # noqa: C901
    """Schema.org JobPosting markup, as career.schema_posting saves it. `requirements` is False for a board that fills
    applicantLocationRequirements with the employer's own country instead of the job's, as Teamtailor does on every
    remote job: a Polish agency's Romania-only job states Poland there."""
    if "jobPosting" not in raw and "place_labels" in raw:
        # Postings collected before the adapter kept the markup hold only its saved labels and workplace: the
        # applicant requirements, saved again as screening_locations, then the job's addresses.
        return labels(raw, skip=0 if requirements else len(raw.get("screening_locations") or []))
    job = lambda: child(raw, "jobPosting")

    def applicants(details):
        """The cited applicant-location fields and the countries they resolve to, or None when any names a place
        that is not a country. A requirement that identifies its place only by `@id` is cited by it."""
        cited, areas = [], []
        for path, item in records(details, "applicantLocationRequirements"):
            name = text(item, "name")
            if field := first((f"jobPosting.{path}.name", name), (f"jobPosting.{path}.@id", text(item, "@id"))):
                cited.append(field)
            areas.append("anywhere" if name.casefold() in _ANYWHERE else code(name))
        return (cited, areas if all(areas) else None) if areas else None

    def addresses(details):
        """Each jobLocation, with its address as a PostalAddress or as text, which schema.org allows."""
        for path, item in records(details, "jobLocation"):
            address = item.get("address")
            if address is not None and not isinstance(address, (str, dict)):
                raise Malformed(f"{path}.address")
            yield path, item, address

    def country_of(address):
        country = address.get("addressCountry")
        return country.get("name") if isinstance(country, dict) else country

    def locations(details):
        for path, item, address in addresses(details):
            ref = f"jobPosting.{path}.address"
            if isinstance(address, str):
                found = place(ref, address)
            else:
                address = address or {}
                found = composed(source(address, "addressLocality", ref), source(address, "addressRegion", ref),
                                 (f"{ref}.addressCountry", country_of(address)),
                                 country=(f"{ref}.addressCountry", country_of(address)))
            yield found or place(f"jobPosting.{path}.name", text(item, "name"))

    def worksite_countries(details):
        """The countries the worksites are in, when every worksite states one. For remote work with no applicant
        requirement, Google defines the posting as remote in that country or at the worksite."""
        cited = []
        for path, _, address in addresses(details):
            country = country_of(address) if isinstance(address, dict) else None
            if not isinstance(country, str) or not code(country) or outside_region(text(address, "addressRegion"),
                                                                                    [code(country)]):
                return None
            cited.append((f"jobPosting.{path}.address.addressCountry", country))
        return (cited, [code(country) for _, country in cited]) if cited else None

    def options():
        details = job()
        telecommute = details.get("jobLocationType") == "TELECOMMUTE"
        remote = [Mode("remote", "jobPosting.jobLocationType", "TELECOMMUTE")] if telecommute else []
        # The worksite country states the hiring area only when no applicant requirement exists. A requirement
        # the code cannot resolve to countries, even one with no name, states none.
        hiring = applicants(details) if requirements else None
        if hiring is None and telecommute:
            hiring = worksite_countries(details)
        return work_options(locations(details), remote, hiring)

    def types():
        value = job().get("employmentType")
        listed = ([(f"employmentType[{index}]", item) for index, item in enumerate(value)] if isinstance(value, list)
                  else [("employmentType", value)])
        return [item for path, label in listed for item in employment(f"jobPosting.{path}", label)]

    def salary():
        terms = child(job(), "baseSalary")
        figures = terms.get("value")
        if isinstance(figures, dict):
            minimum, maximum = (source(figures, key, "jobPosting.baseSalary.value") for key in ("minValue", "maxValue"))
            exact = source(figures, "value", "jobPosting.baseSalary.value")
            low, high = (field if field[1] not in (None, 0, "") else exact for field in (minimum, maximum))
            period = source(figures, "unitText", "jobPosting.baseSalary.value")
        else:
            low = high = source(terms, "value", "jobPosting.baseSalary")
            period = None
        return pay(low, high, source(terms, "currency", "jobPosting.baseSalary"), period)

    return {"work_options": options, "employment_types": types, "pay": salary}


def jobtech_(raw):
    """JobStream states one workplace address. Its employment labels are Swedish, so the description step reads them."""
    def location():
        address = child(raw, "workplace_address")
        found = composed(*(source(address, key, "workplace_address")
                           for key in ("city" if address.get("city") else "municipality", "region", "country")),
                         country=source(address, "country", "workplace_address"))
        # JobStream names countries in Swedish. Its own, which nearly every ad names, is Sweden; another stays unplaced.
        if found and address.get("country") == "Sverige":
            found = replace(found, country="SE", country_field=("workplace_address.country", "Sverige"))
        return found

    return {"work_options": lambda: work_options([location()])}


def forem_localities(raw):
    """Each place of work once. The feed repeats a town in other cases and accents."""
    towns = {}
    for town in raw.get("lieuxtravaillocalite") or []:
        if isinstance(town, str) and town.strip():
            towns.setdefault(folded(town.strip()), town.strip())
    return list(towns.values())


def forem_places(raw):
    """The towns, or the regions when the offer names no town."""
    regions = [region for region in raw.get("lieuxtravailregion") or [] if isinstance(region, str) and region]
    return forem_localities(raw) or ([", ".join(regions)] if regions else [])


def forem_(raw):
    """Le Forem lists towns, or regions when it names none, and the NUTS codes of those regions. Its contract labels
    are French, so the description step reads them."""
    def locations():
        country = next(((f"lieuxtravailregionnuts[{index}]", value) for index, value
                        in enumerate(raw.get("lieuxtravailregionnuts") or []) if isinstance(value, str) and len(value) == 2),
                       None)
        towns = forem_localities(raw)
        for index, label in enumerate(towns or forem_places(raw)):
            yield place(f"lieuxtravaillocalite[{index}]" if towns else "lieuxtravailregion", label, country)

    return {"work_options": lambda: work_options(locations())}


def fields(names, **nested):
    return dict.fromkeys(names.split()) | nested


# The raw fields each mapping reads. Only these define an index posting version and reach its reader.
LABELS = fields("place_labels workplaceType")
POSTAL = fields("addressLocality addressRegion", addressCountry=fields("name"))
JOB_POSTING = fields("", jobPosting=fields(
    "jobLocationType employmentType",
    jobLocation=fields("name", address=POSTAL),
    applicantLocationRequirements=fields("name @id"),
    baseSalary=fields("currency", value=fields("minValue maxValue value unitText")),
))
ASHBY_ADDRESS = fields("addressCountry", postalAddress=fields("addressCountry"))
BREEZY_LOCATION = fields("name is_remote", country=fields("id name"))
BAMBOOHR_LOCATION = fields("city state province country addressCountry")
WORKDAY_COUNTRY = fields("alpha2Code descriptor")
WORKDAY = fields("", jobPostingInfo=fields(
    "location additionalLocations remoteType timeType", country=WORKDAY_COUNTRY,
    jobRequisitionLocation=fields("", country=WORKDAY_COUNTRY),
))
# Each kind's reader and the shape of the fields it reads. A kind without a mapping reads as a labelled page.
MAPPINGS = {
    "ashby": (ashby, fields("location workplaceType isRemote employmentType", address=ASHBY_ADDRESS,
                            secondaryLocations=fields("location", address=ASHBY_ADDRESS),
                            compensation=fields("", compensationTiers=fields("title", components=fields(
                                "compensationType minValue maxValue currencyCode interval"))))),
    "lever": (lever, fields("country workplaceType", categories=fields("location allLocations commitment"),
                            salaryRange=fields("min max currency interval"))),
    "greenhouse": (greenhouse, fields("", location=fields("name"), offices=fields("location"), metadata=fields("name value"),
                                      pay_input_ranges=fields("min_cents max_cents currency_type title"))),
    "workable": (workable, fields("workplaceType telecommuting",
                                  locations=fields("city region country countryCode"))),
    "workday": (workday_, WORKDAY),
    "breezy": (breezy, fields("", locations=BREEZY_LOCATION, location=BREEZY_LOCATION)),
    "smartrecruiters": (smartrecruiters, fields("", customField=fields("fieldLabel valueLabel"),
                                                language=fields("code"),
                                                location=fields("fullLocation city region country remote hybrid"),
                                                typeOfEmployment=fields("label id"))),
    "recruitee": (recruitee_, fields("remote hybrid on_site employment_type_code",
                                     locations=fields("name country_code country"),
                                     salary=fields("min max currency period"))),
    "personio": (personio, fields("office additionalOffices employmentType timeType",
                                  salaryInformation=fields("min max currencyCode type"))),
    "pinpoint": (pinpoint_, fields("workplace_type employment_type compensation compensation_visible "
                                   "compensation_minimum compensation_maximum compensation_currency "
                                   "compensation_frequency", location=fields("name"))),
    "bamboohr": (bamboohr_, fields("locationType isRemote employmentStatusLabel", atsLocation=BAMBOOHR_LOCATION,
                                   location=BAMBOOHR_LOCATION)),
    "rippling": (rippling_, fields("workLocations employmentType",
                                   locations=fields("name countryCode country workplaceType"),
                                   payRangeDetails=fields("rangeStart rangeEnd currency frequency location"))),
    "oracle": (oracle, fields("", requisition=fields("PrimaryLocation PrimaryLocationCountry WorkplaceType JobSchedule",
                                                      secondaryLocations=fields("Name CountryCode")))),
    "jobtech": (jobtech_, fields("", workplace_address=fields("city municipality region country"))),
    "forem": (forem_, fields("lieuxtravailregionnuts lieuxtravaillocalite lieuxtravailregion")),
    "successfactors": (lambda raw: {}, {}),
    **dict.fromkeys(("jsonld", "strider", "agileengine", "howdy", "icims"), (job_posting, JOB_POSTING)),
    "teamtailor": (lambda raw: job_posting(raw, requirements=False), JOB_POSTING),
    # `web` pages were verified on an employer site by earlier releases, and `extracted` ones read by a written extractor.
    **dict.fromkeys(("codelitt", "taleo", "web", "extracted"), (labels, LABELS)),
}


def _project(value, shape):
    if shape is None:
        return value
    if isinstance(value, dict):
        return {key: _project(value[key], nested) for key, nested in shape.items() if key in value}
    if isinstance(value, list):
        return [_project(item, shape) for item in value]
    # Preserve malformed values and schema.org fields that may also be text or a number.
    return value


def board_inputs(kind, raw):
    """The fields of a board payload that its mapping reads."""
    projected = _project(raw, MAPPINGS.get(kind, MAPPINGS["web"])[1])
    # Office metadata changes independently of job locations. Only version it when it supplies the place.
    if kind == "greenhouse" and isinstance(projected, dict) and not multiple_locations(projected):
        projected.pop("offices", None)
    return projected


def board_facts(kind: str, raw, posting: dict) -> PostingFacts:
    """The facts a board states in its fields. A fact the board does not publish stays unstated, and a payload
    that is missing or malformed leaves every fact its mapping reads unread with read_failed."""
    facts = {}
    if employer := plain(posting.get("company")):
        facts["employer"] = {"claims": [claim(employer, [("company", employer)])]}
    read = MAPPINGS.get(kind, MAPPINGS["web"])[0]
    raw_fields = raw if isinstance(raw, dict) else {}
    # A Workday job URL names the location its fields can leave out. The URL is a posting field, so reading it there
    # re-versions no posting, as adding it to Workday's projected fields would.
    readers = read(raw_fields, posting.get("url")) if kind == "workday" else read(raw_fields)
    for name, read in readers.items():
        try:
            facts[name] = {"claims": read()} if isinstance(raw, dict) else {"unread_cause": "read_failed"}
        except Malformed:
            facts[name] = {"unread_cause": "read_failed"}
        except Unattributed:
            facts[name] = {}
    # A failed board read may list the residence, so a title never stands in for it.
    options = facts.setdefault("work_options", {})
    if "unread_cause" not in options:
        try:
            options["claims"] = posting_locations(kind, raw_fields, posting, options.get("claims", []))
        except Malformed:
            facts["work_options"] = {"unread_cause": "read_failed"}
    return PostingFacts.model_validate(facts)


def posting_locations(kind, raw, posting, claims):
    """Use a structured job location before falling back to offices. Titles can only add options."""
    if not any(item["value"].get("worksites") or item["value"].get("hiring_area") for item in claims):
        description = posting.get("description") or ""
        if (fields := location_fields(description)) is not None:
            claims.extend(fields)
        elif kind == "greenhouse" and not claims:
            claims = greenhouse_offices(raw, description)
    return [*claims, *title_options(plain(posting.get("title")))]


def location_fields(description):
    """An explicit Location field can name a country even when the posting states no work mode.
    None means no field. An incomplete list supplies no restriction and prevents an office fallback."""
    countries, quotes = [], []
    for index, line in enumerate(description.split("\n")):
        label, colon, value = line.partition(":")
        if not colon or label.strip().casefold() != "location":
            continue
        if pay_sections(description)[index]:
            continue
        if not (country := country_named(value.strip())):
            return []
        countries.append(country)
        quotes.append(line.strip())
    if countries:
        return [{"source": "description", "ref": "description", "quote": posting_facts.PASSAGE_MARK.join(quotes),
                 "value": {"hiring_area": list(dict.fromkeys(countries))}}]
    return None


def title_options(title):
    """The work options a title's location suffix states, as `Remote, Latin America` does in `Data Engineer - Remote,
    Latin America`. A board that lists such a posting once per city states only one of its places, so the title is a
    source of its own beside the board's location. A title is short and loosely written, so its options are uncertain:
    one that fits the search keeps the job visible with a flag where the board would hide it, but none ever hides or
    clears a job. A mode with no place, as in `Analyst (Remote)`, takes the board's places like any unplaced option.

    The suffix is a run of adjacent parts at the title's start or end that each name a mode, only countries or regions,
    or both, as in `Remote - LATAM - Argentina` or `Hybrid, US | Remote, Brazil`. A new option starts after one that names a
    mode and a place, at a part that names a mode or follows a pipe or a joining word, as in `Mexico (Hybrid) or Brazil
    (Remote)`. A part beside the run that may be about location but is not read, such as a city, `excluding
    Brazil` or `100% Remote India`, may narrow the run or add an option, so the run states nothing then. Parts with
    no letters, such as a requisition number, are skipped. The title states no worksite."""
    text = " ".join((title or "").split())[:TITLE_CHARS]
    parts, joined, listed, pipe = [], [], [], False
    for index, piece in enumerate(_TITLE_PART.split(text)):
        if index % 2:
            pipe = pipe or "|" in piece
        elif re.search(r"[^\W\d_]", piece):
            core = _TITLE_JOINER.sub("", piece.strip())
            if parts:
                joined.append(pipe or core != piece.strip())
                listed.append(core != piece.strip())
            parts.append(core)
            pipe = False
    read = [title_part(part) for part in parts]
    found = []
    for first, last in [(0, next((i for i, item in enumerate(read) if item is None), len(read))),
                        (next((i + 1 for i in reversed(range(len(read))) if read[i] is None), 0), len(read))]:
        # A part the reader cannot place beside the run may be another option, as `UAE` is in `Remote (UAE) | Remote
        # (Saudi Arabia)`: so is one a joining word ties to the run, or one beyond which another part is about
        # location. A run that starts and ends with a bare mode, as `Remote (Japan) | Remote` before `(Korea)`, leaves
        # one mode's place outside it.
        if first == last or any(location_like(part) for part in parts[:first] + parts[last:]) or (
                listed[first - 1] if first else last < len(parts) and listed[last - 1]) or (
                last - first > 1 and not read[first][1] and not read[last - 1][1]):
            continue
        options = [[first]]
        for index in range(first + 1, last):
            whole = any(read[i][0] for i in options[-1]) and any(read[i][1] for i in options[-1])
            options[-1:] = [options[-1], [index]] if whole and (read[index][0] or joined[index - 1]) else \
                [options[-1] + [index]]
        # Options are certain when a pipe or a joining word parts each, or every part names both a mode and a place,
        # and each names a mode. Otherwise which place goes with which mode is unsure, so every mode takes them all.
        certain = all(any(read[i][0] for i in option_) for option_ in options) and (
            all(joined[option_[0] - 1] for option_ in options[1:]) or all(all(read[i]) for i in range(first, last)))
        for option_ in options if certain else [list(range(first, last))]:
            modes = list(dict.fromkeys(mode_ for i in option_ for mode_ in read[i][0]))
            places = [read[i][1] for i in option_ if read[i][1]]
            # Places a pipe or a joining word parts, or that a mode named more than once separates, are alternatives.
            unsure = sum(len(read[i][0]) for i in option_) > 1 or any(joined[i - 1] for i in option_[1:]) or (
                not certain and len(options) > 1)
            found += [claim({"mode": mode_, "hiring_area": hiring(places, unsure) if places else None,
                             "worksites": [], "worksite_countries": None, "uncertain": True}, [("title", title)])
                      for mode_ in modes]
    return list({(item["value"]["mode"], str(item["value"]["hiring_area"])): item for item in found}.values())


def hiring(places, unsure):
    """The hiring area a title option's places state. A place inside all the others narrows them, as Argentina does
    `LATAM` in `Remote - LATAM - Argentina`. Alternatives, places that do not nest, and a worldwide place state them
    all, which keeps the job visible."""
    if ["anywhere"] in places:
        return "anywhere"
    inside = [] if unsure else [places_ for places_ in places if all(set(places_) <= set(other) for other in places)]
    return list(dict.fromkeys(inside[0] if inside else [country for places_ in places for country in places_]))


def title_part(part):
    """The modes and the countries a title part names, or None for a part that is not only about location. A bare
    `Global` or `Worldwide` describes the role's scope, so it states an area only beside a mode, as `Remote Anywhere`."""
    modes, where = label_part(part)
    area_ = title_place(where) if where else None
    if area_ == ["anywhere"] and not modes:
        area_ = None
    return (modes, area_) if (modes or area_) and (area_ or not where) else None


def location_like(part):
    """Whether a part may be about location: a mode word, a city or country the reader resolves, or an exclusion. A
    part such as `100% Remote India` reads as neither, but may be another option."""
    _, where = label_part(part)
    areas, _, reached, _ = located(where, None) if where else ([], None, [], False)
    return bool(areas or reached or _EXCLUSION.search(part) or _MODE_ANYWHERE.search(part))


def title_place(where):
    """The countries a title part names when it names only countries or regions. Codes count only alone, since
    `AI/ML` is a field, not Anguilla and Mali. A country whose name holds `and`, such as Trinidad and Tobago, is one."""
    areas, site, _, _ = located(where, None)
    pieces = [piece.strip() for piece in re.split(rf",|{_AREA_LIST.pattern}", where, flags=re.I) if piece.strip()]
    named = len(pieces) == 1 or country_named(where) or all(
        country_data.region(piece) or country_named(piece) for piece in pieces)
    return areas if areas and not site and named else None

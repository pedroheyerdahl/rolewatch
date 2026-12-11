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

from ..countries import COUNTRIES, folded
from .. import countries as country_data, places, posting_facts
from ..posting_facts import PostingFacts
from .common import employment_terms, plain

# Labels of employer-defined fields that hold the work mode or the employment type.
MODE_FIELDS = frozenset({"workplace type", "role type", "work arrangement", "location type"})
EMPLOYMENT_FIELDS = frozenset({"employment type", "type of employment", "contract type", "type of contract"})
# A mode field's value, compared by its letters: the mode words, plus the terms boards use in mode fields.
_MODE_TERMS = {
    **{re.sub(r"[\W\d_]", "", word.casefold()): mode for mode, words in posting_facts.MODE_WORDS.items() for word in words},
    "home": "remote", "virtual": "remote", "distributed": "remote", "partiallyremote": "hybrid", "office": "onsite",
    "hybridwork": "hybrid", "hybridworking": "hybrid",
    # Oracle tenants' own names for its on-site and remote codes (ORA_ON_SITE, ORA_REMOTE).
    "workfromoffice": "onsite", "onsitewithflexibility": "onsite", "fulltimeofficefto": "onsite", "vorort": "onsite",
    "remoteworkrw": "remote",
}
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
    return _MODE_TERMS.get(re.sub(r"[\W\d_]", "", value.casefold()))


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


# Work options


@dataclass(frozen=True)
class Mode:
    mode: str | None
    ref: str
    quote: str


def mode(ref, value, fallback=None):
    """The mode a field states. An absent field states none, and so does a placeholder such as Lever's `unspecified`.
    A field that is not text fails the fact, and text no term reads, such as `Hybrid/Remote` or `Flexible`, is a mode
    of None, which keeps the posting's places out of known countries. The fallback, such as a remote flag, stands in
    for an absent or unread field."""
    if value is None or value == "" or isinstance(value, str) and re.sub(r"[^a-z]", "", value.casefold()) in places.NO_PLACE:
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
              and not places.no_place(plain(value))]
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


def entries(location, stated=None):
    """The entries one location field holds. Mode words in labels count only when no field states a mode (`stated` is
    None), except that a place the label gives only office modes, as `The Hague - hybrid` or the offices in
    `Remote/Boston/San Francisco`, is no place of a remote workplace type: it is left to an office option of its own."""
    labelled = stated is None
    parts = list(places.label_parts(location.label))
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
            if not where or stated == {"remote"} and modes and "remote" not in modes:
                continue
            for mode in (modes or [shared]) if labelled else [None]:
                groups.setdefault(mode, []).append(where)
        found = [Entry(mode, wheres, cite) for mode, wheres in groups.items()]
        if "remote" in placeless:
            found.insert(0, Entry("remote" if labelled else None, [], cite, bare=True))
        if shared and labelled and not groups:
            # A label that names only a mode, such as `Hybrid`, states that mode at no named place.
            found.append(Entry(shared, [], cite))
    # A place is in a known country only when it reads cleanly: no mode word left inside it and no mode field that no
    # term reads. A board's one country field, as Lever's, cannot say which place it is for, so a place that names
    # another country disputes it: `San Francisco, CA; Toronto, ON, Canada` with `US` puts no place in a known country.
    # A region that holds that country, as `Latam` with `AR`, agrees with it and keeps its area.
    unread = location.mode is not None and location.mode.mode is None
    for entry in found:
        for where in entry.where:
            if unread or places.MODE_ANYWHERE.search(where):
                entry.sites.append(where)
                entry.unplaced = True
                continue
            # A piece that is the board's own country, even as a code, agrees with it: `NL` in `Groenlo, NL` is the
            # Netherlands there, not Newfoundland.
            if location.country and location.country not in {code(piece.strip()) for piece in places.PIECE.split(where)}:
                own = places.resolve(where)
                if {*own.area, *own.countries} - {"anywhere", location.country} and location.country not in own.area:
                    entry.sites.append(where)
                    entry.disputed = True
                    continue
            found_ = places.resolve(where, location.country)
            areas, site, reached, grounded = found_.area, found_.site, found_.countries, found_.grounded
            entry.areas += areas
            entry.sites += [site] if site else []
            entry.reached += reached
            entry.unplaced = entry.unplaced or not (areas or reached)
            if grounded:
                entry.cites = [*entry.cites, location.country_field]
    return found


def option(mode, entries_, cites=(), areas=None):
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
    if any(entry.disputed for entry in entries_):
        hiring, placed = [], False
    return claim({"mode": mode, "hiring_area": "anywhere" if "anywhere" in hiring else list(dict.fromkeys(hiring)) or None,
                  "worksites": list(dict.fromkeys(sites)),
                  "worksite_countries": list(dict.fromkeys(reached)) if placed else None},
                 [*cites, *(cite for entry in entries_ for cite in entry.cites)])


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
    # A mode field no term reads states no mode, and its places are in no known country.
    unread = any(item and item.mode is None for item in modes)
    modes = [item for item in modes if item and item.mode]
    stated = {item.mode for item in modes}
    found = [entry for location in places for entry in entries(location, None if not modes and not applicants else stated)]
    for entry in found:
        entry.unplaced = entry.unplaced or unread
    if not modes and not applicants:
        # Beside a bare Remote and offices the labels name, as `Remote/Boston/San Francisco` with a secondary `San
        # Francisco`, a place with no mode is another office, not where the remote option hires.
        offices = list(dict.fromkeys(entry.mode for entry in found if entry.mode in ("hybrid", "onsite")))
        if offices and any(entry.bare and entry.mode == "remote" for entry in found):
            found = [replace(entry, mode=mode) for entry in found
                     for mode in (offices if entry.mode is None and not entry.bare else [entry.mode])]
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
    other = [entry for location in places for entry in entries(location)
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
    if market_label and not (countries := code(places.label_part(market_label)[1])):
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

    return {
        "work_options": lambda: work_options([place("location.name", text(child(raw, "location"), "name"))],
                                             [mode(path, value) for path, value in metadata(MODE_FIELDS)]),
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
    return places.known(name) or re.sub(r"[\W\d_]", "", name.casefold()) in _MODE_TERMS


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
                                     if _named(words, start, end, places.qualifier)), None)):
        is_city = lambda joined: "city" in places.lookup(joined).readings
        city = next(filter(None, (_named(words, start, state[0], is_city) for start in range(state[0]))), None)
        names = [*filter(None, [city]), _named(words, *state, places.qualifier)]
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
            areas.append("anywhere" if name.casefold() in places.ANYWHERE else code(name))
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
            if not isinstance(country, str) or not code(country) or places.outside_region(
                    text(address, "addressRegion"), code(country)):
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
    "greenhouse": (greenhouse, fields("", location=fields("name"), metadata=fields("name value"),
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
    return _project(raw, MAPPINGS.get(kind, MAPPINGS["web"])[1])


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
    # A board read that failed may list the residence, so a title never stands in for it.
    options = facts.setdefault("work_options", {})
    if "unread_cause" not in options:
        options["claims"] = [*options.get("claims", []), *title_options(plain(posting.get("title")))]
    return PostingFacts.model_validate(facts)


def title_options(title):
    """The work options a title's location suffix states, as uncertain board claims citing the title."""
    return [claim({"mode": option["mode"], "hiring_area": option["hiring_area"], "worksites": [],
                   "worksite_countries": None, "uncertain": True}, [("title", title)])
            for option in places.title_hints(title).options]

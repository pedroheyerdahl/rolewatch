"""Shared board adapter configuration, URL matching, and posting fields."""
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from html import unescape
from html.parser import HTMLParser
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from publicsuffixlist import PublicSuffixList

_HTML_TAG = re.compile(r"</?[A-Za-z][\w:-]*(?=[\s/>])[^<>]*>")
_HIDDEN_TAGS = ("script", "style", "noscript", "svg")
_BLOCK_TAGS = ("p", "div", "li", "br", "h1", "h2", "h3", "h4", "tr")
TENANT = r"[a-z0-9][a-z0-9-]{0,62}"
SITE_SLUG = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}"
_SUFFIXES = PublicSuffixList()
_TRACKING = re.compile(r'^(?:utm_.+|gclid|fbclid|msclkid|gh_src)$', re.I)
_RESERVED = {'local', 'localhost', 'internal', 'intranet', 'invalid', 'test', 'example', 'onion'}


class VisibleText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def _tag(self, tag, step):
        if tag in _HIDDEN_TAGS:
            self.hidden = max(0, self.hidden + step)
        elif not self.hidden and tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_starttag(self, tag, attrs):
        self._tag(tag, 1)

    def handle_endtag(self, tag):
        self._tag(tag, -1)

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def plain(value):
    text = str(value or "")
    # Greenhouse and Word can wrap escaped markup inside an HTML fragment.
    for _ in range(4):
        if _HTML_TAG.search(text):
            parser = VisibleText()
            parser.feed(text)
            parser.close()
            text = "".join(parser.parts)
        else:
            decoded = unescape(text)
            if decoded == text:
                break
            text = decoded
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def format_description(fields):
    # Remove exact duplicates and format variants contained in a more complete field.
    cleaned = []
    for label, value in fields:
        text = plain(value)
        if not text: continue
        norm = re.sub(r"\W+", " ", text.casefold()).strip()
        if any(norm == old_norm or (norm and norm in old_norm) for _, old_norm, _ in cleaned):
            continue
        cleaned = [(l, n, t) for l, n, t in cleaned if not (n and n in norm)]
        cleaned.append((label, norm, text))
    return "\n\n".join(f"{label}:\n{text}" if label and label != "Role" else text for label, _, text in cleaned)


def extended_description(raw):
    fields = [("Role", raw.get("description") or raw.get("descriptionPlain")),
              ("Opening", raw.get("opening") or raw.get("openingPlain")),
              ("Description", raw.get("descriptionBody") or raw.get("descriptionBodyPlain"))]
    for item in raw.get("lists", []) or []:
        if isinstance(item, dict):
            content = item.get("content") or item.get("text")
            label = item.get("text") if item.get("content") else item.get("title") or "Details"
            fields.append((plain(label), content))
    fields += [("Additional information", raw.get("additionalPlain") or raw.get("additional")),
               ("Compensation", raw.get("salaryDescriptionPlain") or raw.get("salaryDescription"))]
    return format_description(fields)


def _board_description(raw):
    return plain(raw.get("content") or raw.get("description"))


def range_pay(low, high, currency, period):
    """Format a structured pay range and its annual maximum when the period allows one."""
    amounts = []
    for value in (low, high):
        try:
            amounts.append(float(value) if value not in (None, "") else None)
        except (TypeError, ValueError):
            return "Not disclosed", None
    low, high = amounts
    if not low and not high:
        return "Not disclosed", None
    if not (isinstance(currency, str) and re.fullmatch(r"[A-Z]{3}", currency)
            and all(value is None or 0 <= value < 10**12 for value in (low, high)) and (not low or not high or low <= high)):
        return "Not disclosed", None
    period = re.sub(r"ly$", "", str(period or "").strip().casefold()).replace("dai", "day")
    if low and high:
        amount = f"{high:,.0f}" if low == high else f"{low:,.0f} – {high:,.0f}"
    else:
        amount = f"Up to {high:,.0f}" if high else f"From {low:,.0f}"
    multiplier = {"year": 1, "annual": 1, "month": 12}.get(period)
    return " ".join(filter(None, (currency, amount, f"per {period}" if period else None))), (
        (currency, high * multiplier) if multiplier and high else None)


_TYPES = {
    "fulltime": "full-time", "parttime": "part-time", "contract": "contract",
    "contractor": "contract", "independentcontractor": "contract", "freelance": "contract",
    "temporary": "temporary", "fixedterm": "temporary", "intern": "internship",
    "internship": "internship", "volunteer": "volunteer", "other": "other",
    "temp": "temporary", "trainee": "internship", "traineeship": "internship",
}
# ATS enums that combine hours with a contract term.
_COMBINED_TYPES = {
    "fulltimecontract": ("full-time", "contract"), "parttimecontract": ("part-time", "contract"),
    "fulltimepermanent": ("full-time",), "parttimepermanent": ("part-time",),
    "permanentfulltime": ("full-time",), "permanentparttime": ("part-time",),
    "fulltimefixedterm": ("full-time", "temporary"), "parttimefixedterm": ("part-time", "temporary"),
    "fixedtermfulltime": ("full-time", "temporary"), "fixedtermparttime": ("part-time", "temporary"),
    "salariedft": ("full-time",), "salariedpt": ("part-time",), "hourlyft": ("full-time",), "hourlypt": ("part-time",),
}


def employment_terms(label):
    """The employment types one ATS enum or label names, or an empty tuple."""
    term = re.sub(r"[^a-z]", "", label.casefold())
    return _COMBINED_TYPES.get(term) or ((_TYPES[term],) if term in _TYPES else ())


@dataclass(frozen=True)
class ListedRow:
    """A listing row as a detail target. It compares and hashes by its requisition, so a crawl can look up the postings
    it holds, while the detail read keeps the row's own data."""
    requisition: str
    row: dict = field(compare=False, repr=False)


@dataclass(frozen=True)
class Adapter:
    route: tuple[tuple[str, ...] | re.Pattern[str], re.Pattern[str]]
    opening: tuple[str, str, str | None] | None = None
    public_host: tuple[str, ...] | None = None
    search_domains: tuple[str, ...] = ()
    lead: Callable | None = None
    # The requisition exactly as a public URL writes it, for adapters whose lead shortens it to match more crawl
    # targets. An identity key holds the uncut ID, since a shortened one can name several openings.
    url_requisition: Callable | None = None
    places: Callable = lambda raw: raw.get("place_labels", [])
    description: Callable = _board_description
    salary: Callable = lambda _raw: ("Not disclosed", None)
    screening: Callable | None = None
    read_board: Callable | None = None
    detail_targets: Callable | None = None
    fetch_detail: Callable | None = None
    # Maps a detail target to its requisition, so a crawl can reuse details it already holds.
    target_requisition: Callable = lambda _source, target: target.requisition if isinstance(target, ListedRow) else target
    # Caps details read for requisitions the crawl does not hold, so a large site is read over several crawls.
    new_detail_limit: int | None = None
    # A held posting this returns True for is read again instead of reused.
    expired: Callable = lambda _raw: False
    # Payload fields this adapter's own readers (places, screening, expired) use beyond its fact mapping, which the
    # index keeps with a stored posting (boards.facts.stored_shape).
    stored_fields: dict | None = None
    # The board's identity is in its query, as on SuccessFactors' career?company= pages.
    query_route: bool = False
    # The provider answers a board ID in any letter case, so "SIXT" and "sixt" are one board.
    case_insensitive: bool = False
    # A public employment-service feed: its endpoint and the service that publishes it. Feeds carry many employers,
    # so the index registers them itself and no workspace watches one.
    feed: tuple[str, str] | None = None
    # A change feed: read_changes(source, since) yields (rows, removed requisitions, read through) batches. The batches
    # of a whole listing have no removals (None), and only the last reads through a time.
    read_changes: Callable | None = None

    def route_target(self, parts):
        return f"{parts.path}?{parts.query}" if self.query_route else parts.path

    def posting_key(self, kind: str, board_url: str, requisition: str) -> str:
        board = urlsplit(board_url)
        slug = unquote(self.route[1].fullmatch(self.route_target(board)).group(1))
        if self.fetch_detail:
            slug = board.hostname.split(".")[0] if kind == "breezy" else slug.lower()
        return f"{kind}:{board.hostname}:{slug}:{requisition}"


def public_url(value):
    """Canonicalize plausible public HTTPS DNS URLs without resolving them."""
    if not isinstance(value, str) or "\\" in value or any(ord(c) < 33 or ord(c) == 127 for c in value):
        return None
    try:
        parts = urlsplit(value)
        host = parts.hostname
        if parts.scheme != 'https' or not host or parts.username is not None or parts.password is not None or parts.port is not None:
            return None
        host = host.encode('idna').decode('ascii').lower().rstrip('.')
        labels = host.split('.')
        if (len(labels) < 2 or labels[-1] in _RESERVED or len(labels[-1]) < 2
                or not re.fullmatch(r'[a-z][a-z0-9-]*', labels[-1])
                or any(not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label) for label in labels)):
            return None
        if all(re.fullmatch(r'(?:0x[0-9a-f]+|[0-9]+)', label) for label in labels):
            return None
        query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not _TRACKING.match(k)])
        url = urlunsplit(('https', host, parts.path or '/', query, ''))
        return url if len(url) <= 2048 else None
    except (ValueError, UnicodeError):
        return None


def host_of(url: str) -> str:
    """Return the host of a public URL, ignoring its www prefix."""
    return urlsplit(url).hostname.removeprefix("www.")


def registrable_domain(url):
    return _SUFFIXES.privatesuffix(urlsplit(url).hostname) if url else None


def https_parts(value):
    """Split an HTTPS URL that has a plain host: no credentials and no explicit port."""
    if not isinstance(value, str):
        raise ValueError("Not an HTTPS URL")
    parts = urlsplit(value.strip())
    if (parts.scheme != "https" or not parts.hostname or parts.username is not None
            or parts.password is not None or parts.port is not None):
        raise ValueError("Not an HTTPS URL")
    return parts


def matches_host(hosts, host):
    return hosts.fullmatch(host) if isinstance(hosts, re.Pattern) else host in hosts


def url_parts(url):
    if not isinstance(url, str) or len(url) > 2048 or re.search(r"\s|[\\\x00-\x1f]", url):
        return None
    try:
        parts = https_parts(url)
    except ValueError:
        return None
    return parts if parts.netloc.lower() == parts.hostname and "." in parts.hostname else None


def opening_path(parts):
    return re.sub(r"/(?:apply|application)$", "", parts.path.rstrip("/"))


def match_opening(adapter, parts, path):
    """Return the company, board URL, and requisition for a recognized posting."""
    if adapter.lead and (lead := adapter.lead(parts, path)):
        return lead
    if adapter.opening:
        pattern, endpoint, company = adapter.opening
        host = parts.hostname
        if matches_host(adapter.public_host or adapter.route[0], host) and (match := re.fullmatch(pattern, path)):
            name = company or match.groupdict().get("company") or host.split(".")[0]
            return name, endpoint.format(host=host, name=name), match["req"].lower()
    return None


def exact_routes(source, adapter, urls, *, strict):
    """Yield each validated requisition and path, including alternate URLs."""
    for url in urls:
        try:
            parts = https_parts(url)
        except ValueError:
            if strict:
                raise
            continue
        path = opening_path(parts)
        lead = match_opening(adapter, parts, path)
        if not lead or lead[1].casefold() != source["url"].casefold():
            if strict:
                raise ValueError("Opening link does not belong to this board")
            continue
        yield lead[2], path


LISTING_PASSES = 3


class MovingListing(ValueError):
    """A listing that changed during every pass. rows holds every row the passes read, and targets, once a detail
    board sets it, the pages those rows name: enough for a partial read that adds and refreshes but closes nothing."""

    def __init__(self, rows):
        super().__init__("ATS pagination stopped before the listing was complete")
        self.rows, self.targets = rows, None


def pages(fetch, rows_key, total_key, identity, *, first_page_total=False, page_size=None):
    """Every row of a paginated listing, from one pass over it that saw no change.

    A listing can change while it is read: a row added pushes others onto later pages, and a row removed pulls
    others onto pages already read, which a pass would miss and a crawl would then close. A pass that repeats a row,
    sees the total change, or ends away from the total starts over, up to LISTING_PASSES times, and then the read
    raises MovingListing. A board that reports its total only on the first page (first_page_total) is read on to a
    page shorter than page_size, since added rows can push others past that total."""
    read = {}
    for _ in range(LISTING_PASSES):
        rows, complete = _listing_pass(fetch, rows_key, total_key, identity, first_page_total, page_size)
        if complete:
            return rows
        read.update((identity(row), row) for row in rows)
    raise MovingListing(list(read.values()))


def _listing_pass(fetch, rows_key, total_key, identity, first_page_total, page_size):
    """The rows of one pass over a listing, and whether the listing stayed unchanged during it."""
    offset, seen, read, total = 0, set(), [], None
    while True:
        payload = fetch(offset)
        if not isinstance(payload, dict):
            raise ValueError("Invalid paginated ATS response")
        rows = payload.get(rows_key)
        reported = total if first_page_total and offset else payload.get(total_key)
        if not isinstance(rows, list) or not isinstance(reported, int) or not all(isinstance(row, dict) for row in rows):
            raise ValueError("Invalid paginated ATS response")
        keys = {identity(row) for row in rows}
        if total not in (None, reported) or keys & seen:
            return read + rows, False  # The page that shows the move still names rows worth a partial read.
        total = reported
        seen |= keys
        read += rows
        offset += len(rows)
        # A pass past the total missed nothing it would close, but rows moved, so it starts over.
        if not rows or offset > total or offset == total and not (first_page_total and len(rows) == page_size):
            return read, offset == total


def employer_brand(name):
    return "".join(c for c in name.casefold() if c.isalnum())

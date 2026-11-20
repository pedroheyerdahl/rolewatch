"""Collect public Ashby, Greenhouse, Lever and Workable boards into normalized, evidence-preserving postings."""
from html import unescape
from html.parser import HTMLParser
import json
import re
from urllib.parse import unquote, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

MAX_RESPONSE_BYTES = 60_000_000
_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,99}$")
_HTML_TAG = re.compile(r"</?[A-Za-z][\w:-]*(?=[\s/>])[^<>]*>")
# Labels that place a role in Brazil, or in a region that contains it.
# shortcut: a city listed without its country is recognized only if named here, extend when a board needs it.
_BRAZIL = re.compile(r"\b(?:bra[sz]il|s[aã]o paulo|rio de janeiro|belo horizonte|bras[ií]lia|porto alegre"
                     r"|curitiba|campinas|florian[oó]polis|recife|fortaleza)\b")
_REGION = re.compile(r"\b(?:latin america|latam|south america|americas|amer|worldwide|world|global|international|anywhere(?! in\b))\b")
_REMOTE = re.compile(r"\b(?:remot[eoa]|distributed|anywhere|work from home)\b")
_OFFICE = re.compile(r"\b(?:hybrid|h[ií]brid[oa]|on-?site|presencial)\b")
_UNPLACED = re.compile(r"\W*(?:remot[eoa]|distributed)?\W*")
LOCAL_EMPLOYER = "Most of this employer's openings are local to Brazil"
_HIDDEN_TAGS = ("script", "style", "noscript", "svg")
_BLOCK_TAGS = ("p", "div", "li", "br", "h1", "h2", "h3", "h4", "tr")
# kind: (API hosts, board route, query that returns complete postings)
_ROUTES = {
    "ashby": (("api.ashbyhq.com",), re.compile(r"^/posting-api/job-board/([^/]+)/?$"), "includeCompensation=true"),
    "greenhouse": (("boards-api.greenhouse.io",), re.compile(r"^/v1/boards/([^/]+)/jobs/?$"), "content=true"),
    "lever": (("api.lever.co", "api.eu.lever.co"), re.compile(r"^/v0/postings/([^/]+)/?$"), "mode=json"),
    "workable": (("apply.workable.com",), re.compile(r"^/api/v1/widget/accounts/([^/]+)/?$"), "details=true"),
}


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


# Every outbound request targets an allowlisted host and must not be redirected off it.
OPENER = build_opener(_NoRedirect())


def https_parts(value):
    """Split an HTTPS URL that has a plain host: no credentials and no explicit port."""
    if not isinstance(value, str):
        raise ValueError("Not an HTTPS URL")
    parts = urlsplit(value.strip())
    if (parts.scheme != "https" or not parts.hostname or parts.username is not None
            or parts.password is not None or parts.port is not None):
        raise ValueError("Not an HTTPS URL")
    return parts


def validate_source(kind: str, url: str) -> str:
    """Validate and canonicalize an exact supported public ATS board endpoint."""
    if kind not in _ROUTES:
        raise ValueError("Unsupported public ATS endpoint")
    parts = https_parts(url)
    hosts, route, _ = _ROUTES[kind]
    match = route.fullmatch(parts.path)
    slug = unquote(match.group(1)) if match else ""
    if (parts.hostname not in hosts or parts.fragment or not match
            or not _SLUG.fullmatch(slug) or slug in (".", "..") or "  " in slug):
        raise ValueError("Unsupported public ATS endpoint")
    # Query parameters are not part of board identity and can carry provider options.
    return urlunsplit(("https", parts.hostname, parts.path.rstrip("/"), "", ""))


def posting_key(kind: str, board_url: str, requisition: str) -> str:
    board = urlsplit(board_url)
    slug = unquote(_ROUTES[kind][1].fullmatch(board.path).group(1))
    return f"{kind}:{board.hostname}:{slug}:{requisition}"


class _VisibleText(HTMLParser):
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


def _plain(value):
    text = str(value or "")
    # Greenhouse and Word can wrap escaped markup inside an HTML fragment.
    for _ in range(4):
        if _HTML_TAG.search(text):
            parser = _VisibleText()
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


def _job_url(value):
    parts = https_parts(value)
    return urlunsplit(("https", parts.netloc.lower(), parts.path, parts.query, ""))


def _fetch_json(url: str):
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "rolewatch"})
    with OPENER.open(request, timeout=25) as response:
        body = response.read(MAX_RESPONSE_BYTES + 1)
    if len(body) > MAX_RESPONSE_BYTES:
        raise ValueError("ATS response exceeded the size limit")
    return json.loads(body)


def collect(source: dict) -> list[dict]:
    """Fetch one ATS board and return its listed postings, normalized."""
    kind = source.get("kind")
    source = {**source, "url": validate_source(kind, source.get("url"))}
    payload = _fetch_json(f"{source['url']}?{_ROUTES[kind][2]}")
    jobs = payload if kind == "lever" else payload.get("jobs") if isinstance(payload, dict) else None
    if not isinstance(jobs, list) or not all(isinstance(raw, dict) for raw in jobs):
        raise ValueError("Invalid ATS response")
    # Only Ashby marks unlisted postings.
    jobs = [raw for raw in jobs if raw.get("isListed") is not False]
    postings = [_normalize(source, raw) for raw in jobs]
    # An employer whose openings are mostly local to Brazil is a Brazilian employer, not an
    # international one that hires in Brazil.
    # shortcut: inferred from the board's own mix, replace with employer data if a source provides it.
    local = sum(_location(kind, raw)[3] for raw in jobs)
    if local >= 5 and local * 2 > len(postings):
        for posting in postings:
            if posting["location_scope"] != "excluded":
                posting["location_scope"] = "excluded"
                posting["location_evidence"] += " | " + LOCAL_EMPLOYER
    return postings


def _normalize(source: dict, raw: dict) -> dict:
    kind = source["kind"]
    title = _plain(raw.get("title") or raw.get("text") or "")
    url = _job_url(raw.get("jobUrl") or raw.get("absolute_url") or raw.get("hostedUrl") or raw.get("url") or "")
    try:
        application_url = _job_url(raw.get("applyUrl") or raw.get("applicationUrl") or raw.get("application_url"))
    except ValueError:
        application_url = None
    description = _description(kind, raw)
    labels, scope, evidence, _ = _location(kind, raw)
    salary, salary_max = _salary(kind, raw)
    # Workable identifies an opening by its shortcode. Public links vary its case.
    stable_id = str(raw.get("id") or raw.get("shortcode") or "").strip().lower() or url
    return {
        "key": posting_key(kind, source["url"], stable_id), "title": title, "company": source.get("company") or source["name"],
        "url": url, "application_url": application_url, "location": " | ".join(labels) or "Not disclosed",
        "location_evidence": evidence, "description": description,
        "salary": salary, "salary_usd_max": salary_max, "location_scope": scope,
        "required_languages": _languages(description), "raw": raw,
    }


def _description(kind, raw):
    fields = []
    if kind == "ashby":
        fields = [("Role", raw.get("descriptionPlain") or raw.get("descriptionHtml")),
                  ("Compensation", raw.get("compensation", {}).get("compensationTierSummary") if isinstance(raw.get("compensation"), dict) else None)]
    elif kind in ("greenhouse", "workable"):
        fields = [("Role", raw.get("content") or raw.get("description"))]
    else:
        fields = [("Role", raw.get("description") or raw.get("descriptionPlain")),
                  ("Opening", raw.get("opening") or raw.get("openingPlain")),
                  ("Description", raw.get("descriptionBody") or raw.get("descriptionBodyPlain"))]
        for item in raw.get("lists", []) or []:
            if isinstance(item, dict):
                content = item.get("content") or item.get("text")
                label = item.get("text") if item.get("content") else item.get("title") or "Details"
                fields.append((_plain(label), content))
        fields += [("Additional information", raw.get("additionalPlain") or raw.get("additional")),
                   ("Compensation", raw.get("salaryDescriptionPlain") or raw.get("salaryDescription"))]
    # Remove exact duplicates and format variants contained in a more complete field.
    cleaned = []
    for label, value in fields:
        text = _plain(value)
        if not text: continue
        norm = re.sub(r"\W+", " ", text.casefold()).strip()
        if any(norm == old_norm or (norm and norm in old_norm) for _, old_norm, _ in cleaned):
            continue
        cleaned = [(l, n, t) for l, n, t in cleaned if not (n and n in norm)]
        cleaned.append((label, norm, text))
    return "\n\n".join(f"{label}:\n{text}" if label and label != "Role" else text for label, _, text in cleaned)


def _places(kind, raw):
    """The role's location labels as the ATS publishes them."""
    if kind == "ashby":
        places = []
        for item in [raw, *(raw.get("secondaryLocations") or [])]:
            if not isinstance(item, dict) or not isinstance(item.get("location"), str):
                continue
            address = item.get("address") if isinstance(item.get("address"), dict) else {}
            postal = address.get("postalAddress") if isinstance(address.get("postalAddress"), dict) else {}
            label, country = item["location"], str(postal.get("addressCountry") or "")
            # The address resolves a bare city. Beside a bare "Remote" it may only be the employer's.
            if country and country.casefold() not in label.casefold() and not _UNPLACED.fullmatch(label.casefold()):
                label = f"{label}, {country}"
            places.append(label)
    elif kind == "greenhouse":
        places = [raw["location"].get("name")] if isinstance(raw.get("location"), dict) else []
    elif kind == "lever":
        categories = raw.get("categories") if isinstance(raw.get("categories"), dict) else {}
        places = categories.get("allLocations") or [categories.get("location")]
    else:
        places = [", ".join(str(item[key]) for key in ("city", "region", "country") if item.get(key))
                  for item in raw.get("locations") or [] if isinstance(item, dict)]
    return list(dict.fromkeys(_plain(place) for place in places if isinstance(place, str) and _plain(place)))


def _location(kind, raw):
    """What the ATS location fields establish: labels, scope, evidence, and whether the role is local to Brazil.

    scope is brazil for a remote role open to Brazil, excluded for an office role or one based
    elsewhere, and unknown when the fields settle neither. Reading the posting text is the model's job.
    """
    labels = _places(kind, raw)
    text = [label.casefold() for label in labels]
    named = [label for label in text if not _UNPLACED.fullmatch(label)]
    open_to_brazil = any(_BRAZIL.search(label) or _REGION.search(label) for label in named)
    stated = re.sub(r"[\s_-]", "", str(raw.get("workplaceType") or "")).casefold()
    office = stated in ("hybrid", "onsite") or any(_OFFICE.search(label) for label in text)
    remote = (stated == "remote" or raw.get("telecommuting") is True
              or any(_REMOTE.search(label) or _REGION.search(label) for label in text))
    if office or (named and not open_to_brazil):
        scope = "excluded"
    else:
        scope = "brazil" if remote and open_to_brazil else "unknown"
    arrangement = raw["workplaceType"] if stated in ("hybrid", "onsite", "remote") else None
    evidence = " | ".join(filter(None, [*labels, arrangement])) or "Not disclosed"
    local = bool(named) and all(_BRAZIL.search(label) and not _REGION.search(label) for label in named)
    return labels, scope, evidence, local


def _salary(kind, raw):
    """Published pay, and its annual USD maximum when the ATS structures one that applies to this role."""
    text, top = "", None
    if kind == "ashby":
        pay = raw.get("compensation") if isinstance(raw.get("compensation"), dict) else {}
        tiers = [tier for tier in pay.get("compensationTiers") or [] if isinstance(tier, dict)]
        # A titled tier is regional or role-specific. It is comparable only if it names Brazil or a
        # region containing it. An untitled tier is comparable only when it is the only one.
        tiers = [tier for tier in tiers if (_BRAZIL.search(title) or _REGION.search(title)
                                            if (title := str(tier.get("title") or "").casefold()) else len(tiers) == 1)]
        amounts = [part["maxValue"] for tier in tiers for part in tier.get("components") or []
                   if isinstance(part, dict) and part.get("compensationType") == "Salary"
                   and part.get("interval") == "1 YEAR" and part.get("currencyCode") == "USD"
                   and isinstance(part.get("maxValue"), (int, float))]
        text, top = _plain(pay.get("compensationTierSummary")), max(amounts, default=None)
    elif kind == "lever":
        pay = raw.get("salaryRange") if isinstance(raw.get("salaryRange"), dict) else {}
        low, high = pay.get("min"), pay.get("max")
        if isinstance(low, (int, float)) and isinstance(high, (int, float)) and high > 1:
            interval = str(pay.get("interval") or "").replace("-salary", "").replace("-", " ")
            text = f"{pay.get('currency') or ''} {low:,.0f} – {high:,.0f} {interval}".strip()
            if pay.get("currency") == "USD" and pay.get("interval") == "per-year-salary":
                top = high
        else:
            text = _plain(raw.get("salaryDescriptionPlain") or raw.get("salaryDescription"))
            # Some employers fill the pay field with company boilerplate.
            if len(text) > 300:
                text = ""
    return text or "Not disclosed", top


def _languages(description):
    languages = r"Portuguese|English|Spanish|German|French|Japanese"
    patterns = [rf"\b(?:fluent|proficient|native|professional level)\s+(?:in\s+)?({languages})\s+(?:is\s+)?required\b",
                rf"\b({languages})\s+(?:fluency|proficiency)(?:\s+is)?\s+required\b",
                rf"\b({languages})\s+is\s+(?:a\s+)?required\b",
                rf"\bmust be\s+(?:fluent|proficient)\s+in\s+({languages})\b",
                rf"\bfluency\s+in\s+({languages})\s+is\s+required\b"]
    found = [m.group(1) for pattern in patterns for m in re.finditer(pattern, description, re.I)]
    return list(dict.fromkeys(value.lower() for value in found))

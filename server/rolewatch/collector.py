"""Small Python interface to the vetted public Jobmaxxing ATS providers."""
from html import unescape
from html.parser import HTMLParser
import json
import re
import subprocess
from pathlib import Path
from urllib.parse import unquote, urlsplit, urlunsplit

BRIDGE = Path(__file__).resolve().parents[1] / "vendor" / "collector.mjs"
_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,99}$")
_HTML_TAG = re.compile(r"</?[A-Za-z][\w:-]*(?=[\s/>])[^<>]*>")
_LOCAL_AUTHORIZATION = r"\bauthori[sz]ation to work in the country where (?:this|the) (?:role|position) is located\b"
_BRAZIL_EXCLUSION = (
    r"\b(?:exclud(?:ing|es)|except(?: for)?|not hiring (?:from|in))\s+(?:brazil|brasil)\b"
    r"|\b(?:brazil|brasil)\b\s+(?:is|are)\s+not\s+(?:eligible|accepted|supported)\b"
)
_ANYWHERE = r"anywhere(?:\s+in\s+the\s+world|(?!\s+(?:in|within|across|throughout|outside|except)\b))"
_REMOTE_REGION = rf"(?:latin america|south america|latam|worldwide|global(?:ly)?|{_ANYWHERE})"
_BROAD_REMOTE = (
    rf"\b(?:remote[\s,:/()–—-]+(?:(?:in|from|across)\s+)?{_REMOTE_REGION}"
    rf"|{_REMOTE_REGION}[\s,:/()–—-]+remote|work from\s+{_ANYWHERE})\b"
    r"(?!\s+(?:company|team|workforce)\b)"
)
_US = r"(?:u\.?s\.?a?\.?|united states(?: of america)?)"
_WORK_LOCATION = (
    rf"(?:only|must be located in|must reside in|require (?:successful )?candidates to (?:be located|reside) in"
    rf"|authorized to work in|eligible to work in|remote in)\s+(?:the\s+)?(?:{_US}|canada|germany|uk|united kingdom)(?=\W|$)"
)
_OFFICE_DAYS = (
    r"\bhybrid\b.{0,45}\bdays? (?:a|per) week in (?:the )?office\b"
    r"|\brequires? in[- ]office attendance (?:\d+|one|two|three|four|five) days? (?:a|per) week\b"
)
_COMPANY_REMOTE = r"^\s*(?:our (?:team members|employees|people|workforce)|we are a fully remote)\b"
_ROUTES = {
    "ashby": ("api.ashbyhq.com", re.compile(r"^/posting-api/job-board/([^/]+)/?$")),
    "greenhouse": ("boards-api.greenhouse.io", re.compile(r"^/v1/boards/([^/]+)/jobs/?$")),
    "lever": (("api.lever.co", "api.eu.lever.co"), re.compile(r"^/v0/postings/([^/]+)/?$")),
}


def validate_source(kind: str, url: str) -> str:
    """Validate and canonicalize an exact supported public ATS board endpoint."""
    if kind not in _ROUTES or not isinstance(url, str):
        raise ValueError("Unsupported public ATS endpoint")
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError as exc:
        raise ValueError("Invalid ATS URL") from exc
    hosts, route = _ROUTES[kind]
    if isinstance(hosts, str): hosts = (hosts,)
    match = route.fullmatch(parts.path)
    slug = unquote(match.group(1)) if match else ""
    if (parts.scheme != "https" or parts.hostname not in hosts or parts.username is not None
            or parts.password is not None or port is not None or parts.fragment
            or not match or not _SLUG.fullmatch(slug) or slug in (".", "..") or "  " in slug):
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

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "svg"):
            self.hidden += 1
        elif not self.hidden and tag in ("p", "div", "li", "br", "h1", "h2", "h3", "h4", "tr"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "svg") and self.hidden:
            self.hidden -= 1
        elif not self.hidden and tag in ("p", "div", "li", "br", "h1", "h2", "h3", "h4", "tr"):
            self.parts.append("\n")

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
    if not isinstance(value, str):
        raise ValueError("Posting has no valid HTTPS job URL")
    try:
        parts = urlsplit(value.strip())
        port = parts.port
    except ValueError as exc:
        raise ValueError("Posting has no valid HTTPS job URL") from exc
    if parts.scheme != "https" or not parts.hostname or parts.username is not None or parts.password is not None or port is not None:
        raise ValueError("Posting has no valid HTTPS job URL")
    return urlunsplit(("https", parts.netloc.lower(), parts.path, parts.query, ""))


def collect(source: dict) -> list[dict]:
    """Fetch one configured ATS board and return normalized, evidence-preserving jobs."""
    canonical = validate_source(source.get("kind"), source.get("url"))
    source = {**source, "url": canonical}
    result = subprocess.run(
        ["node", str(BRIDGE)], input=json.dumps(source), text=True,
        capture_output=True, timeout=40, check=False,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "ATS collection failed")
    payload = json.loads(result.stdout)
    if payload.get("collector") != "jobmaxxing" or not isinstance(payload.get("jobs"), list):
        raise ValueError("Invalid collector response")
    return [_normalize(source, raw) for raw in payload["jobs"]]


def _normalize(source: dict, raw: dict) -> dict:
    kind = source["kind"]
    title = _plain(raw.get("title") or raw.get("text") or "")
    url = _job_url(raw.get("jobUrl") or raw.get("absolute_url") or raw.get("hostedUrl") or "")
    try:
        application_url = _job_url(raw.get("applyUrl") or raw.get("applicationUrl"))
    except ValueError:
        application_url = None
    description = _description(kind, raw)
    locations = []
    workplace = [raw.get("location")]
    for key in ("secondaryLocations", "additionalLocations", "offices", "workplaceLocations"):
        workplace.extend(raw.get(key, []) or [])
    categories = raw.get("categories")
    if isinstance(categories, dict):
        workplace.append(categories.get("location"))
        if isinstance(categories.get("allLocations"), list):
            workplace.extend(categories["allLocations"])
    for item in workplace:
        value = item
        if isinstance(item, dict):
            value = item.get("location") or item.get("name") or item.get("nameWithLevel") or item.get("address")
            country = item.get("addressCountry") or item.get("country")
            if isinstance(country, dict):
                country = country.get("name") or country.get("code")
            if isinstance(value, str) and country:
                value = f"{value}, {country}"
        if isinstance(value, str):
            locations.append(_plain(value))
    countries, scope = _location_proof(raw, description)
    if scope == "excluded" and _requires_office(raw):
        locations.append(raw["workplaceType"])
    locations = list(dict.fromkeys(x for x in locations if x))
    location = " | ".join(locations)
    location_evidence = " | ".join(dict.fromkeys([*locations, *_location_quotes(description)]))
    salary, salary_max = _salary(raw, description, scope)
    raw_id = raw.get("id")
    stable_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else url
    return {
        "key": posting_key(kind, source["url"], stable_id), "title": title, "company": source.get("company") or source["name"],
        "url": url, "application_url": application_url, "location": location or "Not disclosed",
        "location_evidence": location_evidence,
        "description": description, "salary": salary, "salary_usd_max": salary_max,
        "countries": countries, "location_scope": scope, "required_languages": _languages(description), "raw": raw,
    }


def _description(kind, raw):
    fields = []
    if kind == "ashby":
        fields = [("Role", raw.get("descriptionPlain") or raw.get("descriptionHtml")),
                  ("Compensation", raw.get("compensation", {}).get("compensationTierSummary") if isinstance(raw.get("compensation"), dict) else None)]
    elif kind == "greenhouse":
        fields = [("Role", raw.get("content"))]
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


def _requires_office(raw):
    workplace = re.sub(r"[\s_-]", "", str(raw.get("workplaceType") or "")).casefold()
    return workplace in {"hybrid", "onsite"}


def _location_proof(raw, description):
    aliases = {"brazil": "BR", "brasil": "BR", "mexico": "MX", "méxico": "MX", "argentina": "AR",
               "buenos aires": "AR", "caba": "AR", "united states": "US", "united states of america": "US",
               "us": "US", "usa": "US", "united kingdom": "GB", "uk": "GB", "canada": "CA", "germany": "DE",
               "bulgaria": "BG", "hungary": "HU", "poland": "PL", "lithuania": "LT", "romania": "RO",
               "india": "IN", "chile": "CL", "singapore": "SG", "colombia": "CO", "peru": "PE",
               "australia": "AU", "san francisco": "US"}
    codes, location_texts = set(), []
    def add_location(value, found=codes):
        if isinstance(value, dict):
            for key in ("addressCountry", "countryCode", "country"):
                country = value.get(key)
                if isinstance(country, dict): country = country.get("name") or country.get("code")
                if country:
                    country = str(country).strip()
                    code = aliases.get(country.casefold(), country.upper() if len(country) == 2 else None)
                    if code: found.add(code)
            for key in ("name", "location", "nameWithLevel"):
                add_location(value.get(key), found)
            for key in ("address", "postalAddress"):
                add_location(value.get(key), found)
            for key in ("secondaryLocations", "additionalLocations", "offices", "workplaceLocations"):
                for item in value.get(key, []) or []: add_location(item, found)
        elif isinstance(value, list):
            for item in value: add_location(item, found)
        elif value:
            location_texts.append(str(value))
            normalized = str(value).casefold()
            for name, code in aliases.items():
                if re.search(rf"\b{re.escape(name)}\b", normalized): found.add(code)
    # Consult the fields that describe this role's workplace, never the whole raw
    # posting: company boilerplate like "customers worldwide" is not eligibility.
    for key in ("location", "secondaryLocations", "additionalLocations", "offices", "workplaceLocations",
                "locationRestrictions", "eligibleCountries", "allowedCountries", "countries"):
        add_location(raw.get(key))
    requires_office = _requires_office(raw)
    address_country = set()
    if requires_office:
        add_location(raw.get("address"), address_country)
        codes.update(address_country)
    categories = raw.get("categories")
    if isinstance(categories, dict):
        add_location(categories.get("allLocations") or categories.get("location"))
    location = " ".join(location_texts).casefold()
    body = description.casefold()
    # A dedicated Location section is role-location evidence; arbitrary mentions in
    # the JD are not. It also lets the collector retain a meaningful exact quote.
    section = re.search(r"(?:^|\n)\s*(?:#{1,4}\s*)?(?:work\s+)?location\s*:?\s*\n([^\n#]+(?:\n(?!\s*(?:#{1,4}\s*)?[A-Z][^\n]{0,45}\s*$)[^\n#]+)*)", description, re.I)
    section_text = section.group(1).strip().casefold() if section else ""
    location_context = " ".join(part for part in (location, section_text) if part)
    body_positive = bool(re.search(_BROAD_REMOTE, body))
    brazil_positive = bool(re.search(r"\b(?:brazil|brasil)\b.{0,55}\b(?:eligible|available|accepted|remote|hire|hiring|work from|work location|employment)\b|\b(?:eligible|available|accepted|remote|hire|hiring|work from|work location|employment|must reside)\b.{0,55}\b(?:brazil|brasil)\b", body))
    loc_positive = (
        bool(re.search(r"\b(?:brazil|brasil|latin america|south america|latam|worldwide)\b", location_context))
        or bool(re.search(_BROAD_REMOTE, location_context))
        or any(re.fullmatch(_REMOTE_REGION, value.strip().casefold()) for value in [*location_texts, section_text])
    )
    explicit_br = "BR" in codes or bool(re.search(r"\b(brazil|brasil)\b", location_context))
    offices = [item for key in ("secondaryLocations", "additionalLocations", "offices", "workplaceLocations")
               for item in raw.get(key, []) or []]
    office_countries = []
    for office in offices:
        found = set()
        add_location(office, found)
        office_countries.append(found)
    restrictive = bool(re.search(_WORK_LOCATION, body + "\n" + location_context)) or bool(re.search(
        rf"\b(?:{_US}|canada|germany|uk|united kingdom)(?=\W|$)\s+(?:applicants|residents|work authorization|only)\b",
        body + "\n" + location_context,
    ))
    primary = set(address_country)
    add_location(raw.get("location"), primary)
    if isinstance(categories, dict):
        add_location(categories.get("location"), primary)
    codes.update(primary)
    restrictive |= (requires_office or bool(re.search(_OFFICE_DAYS, body))) and bool(primary) and not explicit_br and all(office_countries)
    named_locations = {value.casefold().strip() for value in [*location_texts, section_text]}
    # Exact regional labels and explicit country-qualified Remote labels are role scope.
    scoped_remote = "remote" not in named_locations and any(re.fullmatch(
        rf"north america|(?:{_US})|(?:{_US})[ ,:-]+remote|remote[ ,:(-]+(?:{_US})\)?", value,
    ) for value in named_locations)
    country_list = (isinstance(categories, dict) and bool(categories.get("allLocations"))
                    and bool(raw.get("country")) and "remote" not in named_locations)
    for label in named_locations:
        countries = re.split(r"\s*,\s*", label)
        if len(countries) > 1 and all(country in aliases for country in countries):
            country_list = True
    if not requires_office:
        add_location(raw.get("address"), address_country)
    country_list |= bool(aliases.get(str(raw.get("location")).casefold()) in address_country and not offices)
    listed_scope = (scoped_remote or country_list) and bool(codes or scoped_remote) and not loc_positive
    if codes and not explicit_br and re.search(_LOCAL_AUTHORIZATION, body):
        return sorted(codes), "excluded"
    if re.search(_BRAZIL_EXCLUSION, body) or re.search(_BRAZIL_EXCLUSION, location_context):
        return sorted(codes), "unknown" if "BR" in codes else "excluded"
    allowed = raw.get("eligibleCountries") or raw.get("allowedCountries")
    if isinstance(allowed, list) and allowed and all(isinstance(code, str) and re.fullmatch(r"[A-Za-z]{2}", code) for code in allowed):
        allowed_codes = {code.upper() for code in allowed}
        if "BR" not in allowed_codes:
            return sorted(allowed_codes), "excluded"
        codes.update(allowed_codes)
        explicit_br = True
    # ATS enumerations are positive evidence of their supported locations. A plain
    # address is not: conflicting remote language leaves the answer unresolved.
    listed = any(raw.get(key) for key in ("secondaryLocations", "additionalLocations", "workplaceLocations", "eligibleCountries", "allowedCountries", "locationRestrictions"))
    positive = brazil_positive or loc_positive or explicit_br or body_positive
    if restrictive or listed_scope:
        role_remote = any(re.search(_BROAD_REMOTE, line) and not re.search(_COMPANY_REMOTE, line)
                          for line in body.splitlines())
        eligible = brazil_positive or loc_positive or explicit_br or role_remote
        return (sorted(codes | {"BR"}), "unknown") if eligible else (sorted(codes), "excluded")
    if positive:
        return sorted(codes | {"BR"}), "brazil"
    if listed and codes and "BR" not in codes and not (requires_office and offices):
        return sorted(codes), "excluded"
    return sorted(codes), "unknown"


def _location_quotes(description):
    """Retain short literal lines that directly establish role location eligibility."""
    patterns = (
        _BRAZIL_EXCLUSION,
        _LOCAL_AUTHORIZATION,
        r"\b(?:h[ií]brid[oa] en|d[ií]as presenciales por semana)\b",
        r"\b(?:brazil|brasil)\b.{0,55}\b(?:eligible|available|accepted|remote|hire|hiring|work from|work location|employment)\b",
        r"\b(?:eligible|available|accepted|remote|hire|hiring|work from|work location|employment|must reside)\b.{0,55}\b(?:brazil|brasil)\b",
        _BROAD_REMOTE,
        _WORK_LOCATION,
        _OFFICE_DAYS,
        r"\b(?:u\.s\.?|u\.?s\.?|usa|united states(?: of america)?|canada|germany|uk|united kingdom)(?=\W|$)\s+(?:applicants|residents|work authorization|only)\b",
    )
    return [line.strip() for line in re.split(r"\n+", description)
            if 0 < len(line.strip()) <= 240 and any(re.search(pattern, line, re.I) for pattern in patterns)]


def _salary(raw, description, scope):
    texts = []
    applicable = []
    comp = raw.get("compensation")
    if isinstance(comp, dict):
        for tier in comp.get("compensationTiers") or []:
            if isinstance(tier, dict):
                title = str(tier.get("title") or "")
                value = str(tier.get("tierSummary") or tier.get("summary") or "")
                if title or value:
                    texts.append(f"{title}: {value}".strip(": "))
                    if re.search(r"\b(brazil|brasil|global|worldwide|rest of the world|all locations)\b", title + " " + value, re.I):
                        applicable.append(value or title)
        texts.extend(str(comp.get(k) or "") for k in ("compensationTierSummary", "summary"))
    texts.extend(str(raw.get(k) or "") for k in ("salaryDescriptionPlain", "salaryDescription", "salary", "salary_range"))
    evidence = " | ".join(dict.fromkeys(x.strip() for x in texts if x.strip()))
    salary = _plain(evidence) or "Not disclosed"
    # Only normalize an annual USD maximum when the source explicitly says that the
    # range applies to Brazil or globally; do not convert foreign tiers or OTE.
    if scope != "brazil":
        return salary, None
    # Tiered salary data is comparable only when the matching tier itself names
    # Brazil or a global/all-location scope. A Brazil location cannot justify using
    # another country's tier.
    parse_text = " | ".join(applicable) if applicable else (salary if not (isinstance(comp, dict) and comp.get("compensationTiers")) else "")
    match = re.search(r"(?:USD\s*)?\$?\s*([\d,]+)\s*(?:-|–|to)\s*(?:USD\s*)?\$?\s*([\d,]+)\s*(?:per year|/year|annually|annual)\b|(?:USD\s*)?\$?\s*([\d,]+)\s*(?:per year|/year|annually|annual)\b", parse_text, re.I)
    if not match or re.search(r"\b(OTE|on-target|commission|equity|total compensation)\b", parse_text, re.I): return salary, None
    nums = [int(x.replace(",", "")) for x in match.groups() if x]
    if not re.search(r"\bUSD\b|\$", parse_text, re.I): return salary, None
    maximum = max(nums)
    return salary, maximum


def _languages(description):
    languages = r"Portuguese|English|Spanish|German|French|Japanese"
    patterns = [rf"\b(?:fluent|proficient|native|professional level)\s+(?:in\s+)?({languages})\s+(?:is\s+)?required\b",
                rf"\b({languages})\s+(?:fluency|proficiency)(?:\s+is)?\s+required\b",
                rf"\b({languages})\s+is\s+(?:a\s+)?required\b",
                rf"\bmust be\s+(?:fluent|proficient)\s+in\s+({languages})\b",
                rf"\bfluency\s+in\s+({languages})\s+is\s+required\b"]
    found = [m.group(1) for pattern in patterns for m in re.finditer(pattern, description, re.I)]
    return list(dict.fromkeys(value.lower() for value in found))

"""Small Python interface to the vetted public Jobmaxxing ATS providers."""
from html.parser import HTMLParser
import json
import re
import subprocess
from pathlib import Path
from urllib.parse import unquote, urlsplit, urlunsplit

BRIDGE = Path(__file__).resolve().parents[1] / "vendor" / "collector.mjs"
_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,99}$")
_BRAZIL_EXCLUSION = (
    r"\b(?:exclud(?:ing|es)|except(?: for)?|not hiring (?:from|in))\s+(?:brazil|brasil)\b"
    r"|\b(?:brazil|brasil)\b\s+(?:is|are)\s+not\s+(?:eligible|accepted|supported)\b"
)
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
    if "<" in text and ">" in text:
        parser = _VisibleText()
        parser.feed(text)
        text = "".join(parser.parts)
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
    description = _description(kind, raw)
    locations = []
    for value in (raw.get("location"),):
        if value: locations.append(_plain(value))
    for key in ("secondaryLocations", "additionalLocations", "offices", "workplaceLocations"):
        for item in raw.get(key, []) or []:
            if isinstance(item, dict):
                value = item.get("location") or item.get("name") or item.get("nameWithLevel") or item.get("address")
                country = item.get("addressCountry") or item.get("country")
                if value and country: value = f"{value}, {country}"
            else: value = item
            if value: locations.append(_plain(value))
    categories = raw.get("categories")
    if isinstance(categories, dict):
        for value in categories.values():
            if value and _plain(value) not in locations: locations.append(_plain(value))
    locations = list(dict.fromkeys(x for x in locations if x))
    locations.extend(_location_quotes(description))
    location_evidence = " | ".join(dict.fromkeys(locations))
    countries, scope = _location_proof(raw, description)
    salary, salary_max = _salary(raw, description, scope)
    parsed_source = urlsplit(source["url"])
    match = _ROUTES[kind][1].fullmatch(parsed_source.path)
    board_identity = f"{parsed_source.hostname}:{unquote(match.group(1))}"
    raw_id = raw.get("id")
    stable_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else url
    key = f"{kind}:{board_identity}:{stable_id}"
    return {
        "key": key, "title": title, "company": source.get("company") or source["name"],
        "url": url, "location": location_evidence or "Not disclosed", "location_evidence": location_evidence,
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
        fields = [("Role", raw.get("descriptionPlain") or raw.get("description")),
                  ("Opening", raw.get("openingPlain") or raw.get("opening")),
                  ("Description", raw.get("descriptionBodyPlain") or raw.get("descriptionBody"))]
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


def _location_proof(raw, description):
    aliases = {"brazil": "BR", "brasil": "BR", "united states": "US", "united states of america": "US",
               "usa": "US", "united kingdom": "GB", "canada": "CA", "germany": "DE"}
    codes, location_texts = set(), []
    def add_location(value):
        if isinstance(value, dict):
            for key in ("addressCountry", "countryCode", "country"):
                country = value.get(key)
                if isinstance(country, dict): country = country.get("name") or country.get("code")
                if country:
                    country = str(country).strip()
                    code = aliases.get(country.casefold(), country.upper() if len(country) == 2 else None)
                    if code: codes.add(code)
            for key in ("name", "location", "nameWithLevel", "address"):
                if value.get(key): location_texts.append(str(value[key]))
            for key in ("secondaryLocations", "additionalLocations", "offices", "workplaceLocations"):
                for item in value.get(key, []) or []: add_location(item)
        elif isinstance(value, list):
            for item in value: add_location(item)
        elif value:
            location_texts.append(str(value))
            normalized = str(value).casefold()
            for name, code in aliases.items():
                if re.search(rf"\b{re.escape(name)}\b", normalized): codes.add(code)
    # Consult the fields that describe this role's workplace, never the whole raw
    # posting: company boilerplate like "customers worldwide" is not eligibility.
    for key in ("location", "secondaryLocations", "additionalLocations", "offices", "workplaceLocations",
                "locationRestrictions", "eligibleCountries", "allowedCountries", "countries"):
        add_location(raw.get(key))
    categories = raw.get("categories")
    if isinstance(categories, dict): add_location(categories.get("location"))
    location = " ".join(location_texts).casefold()
    body = description.casefold()
    # A dedicated Location section is role-location evidence; arbitrary mentions in
    # the JD are not. It also lets the collector retain a meaningful exact quote.
    section = re.search(r"(?:^|\n)\s*(?:#{1,4}\s*)?(?:work\s+)?location\s*:?\s*\n([^\n#]+(?:\n(?!\s*(?:#{1,4}\s*)?[A-Z][^\n]{0,45}\s*$)[^\n#]+)*)", description, re.I)
    section_text = section.group(1).strip().casefold() if section else ""
    location_context = " ".join(part for part in (location, section_text) if part)
    body_positive = bool(re.search(r"\b(?:work from anywhere in the world|remote anywhere in the world|worldwide remote|remote worldwide|global remote|remote in latin america)\b", body))
    brazil_positive = bool(re.search(r"\b(?:brazil|brasil)\b.{0,55}\b(?:eligible|available|accepted|remote|hire|hiring|work from|work location|employment)\b|\b(?:eligible|available|accepted|remote|hire|hiring|work from|work location|employment)\b.{0,55}\b(?:brazil|brasil)\b", body))
    loc_positive = bool(re.search(r"\b(?:brazil|brasil|latin america|worldwide|global remote|remote anywhere|anywhere in the world)\b", location_context))
    remote_signal = bool(re.search(r"\bremote\b", location_context + " " + body))
    us = r"(?:u\.s\.?|u\.?s\.?|usa|united states(?: of america)?)"
    restriction_pattern = rf"(?:only|must be located in|must reside in|authorized to work in|eligible to work in|remote in)\s+(?:the\s+)?(?:{us}|canada|germany|uk|united kingdom)(?=\W|$)|\b(?:{us}|canada|germany|uk|united kingdom)(?=\W|$)\s+(?:applicants|residents|work authorization|only)\b"
    restrictive = bool(re.search(restriction_pattern, body)) or bool(re.search(restriction_pattern, location_context))
    explicit_br = "BR" in codes or bool(re.search(r"\b(brazil|brasil)\b", location_context))
    if re.search(_BRAZIL_EXCLUSION, body) or re.search(_BRAZIL_EXCLUSION, location_context):
        return sorted(codes), "unknown" if "BR" in codes else "excluded"
    # ATS enumerations are positive evidence of their supported locations. A plain
    # address is not: conflicting remote language leaves the answer unresolved.
    listed = any(raw.get(key) for key in ("secondaryLocations", "additionalLocations", "workplaceLocations", "eligibleCountries", "allowedCountries", "locationRestrictions"))
    if restrictive and (body_positive or brazil_positive or loc_positive or explicit_br):
        return sorted(codes | ({"BR"} if body_positive or brazil_positive or loc_positive or explicit_br else set())), "unknown"
    if body_positive or brazil_positive or loc_positive or explicit_br:
        return sorted(codes | ({"BR"} if body_positive or brazil_positive or loc_positive or explicit_br else set())), "brazil"
    if restrictive or (listed and codes and "BR" not in codes): return sorted(codes), "excluded"
    # A foreign city and generic remote statement conflict; neither proves Brazil.
    if remote_signal and codes - {"BR"}: return sorted(codes), "unknown"
    return sorted(codes), "unknown"


def _location_quotes(description):
    """Retain short literal lines that directly establish role location eligibility."""
    patterns = (
        _BRAZIL_EXCLUSION,
        r"\b(?:brazil|brasil)\b.{0,55}\b(?:eligible|available|accepted|remote|hire|hiring|work from|work location|employment)\b",
        r"\b(?:eligible|available|accepted|remote|hire|hiring|work from|work location|employment)\b.{0,55}\b(?:brazil|brasil)\b",
        r"\b(?:work from anywhere in the world|remote anywhere in the world|worldwide remote|remote worldwide|global remote|remote in latin america)\b",
        r"(?:only|must be located in|must reside in|authorized to work in|eligible to work in|remote in)\s+(?:the\s+)?(?:u\.s\.?|u\.?s\.?|usa|united states(?: of america)?|canada|germany|uk|united kingdom)(?=\W|$)",
        r"\b(?:u\.s\.?|u\.?s\.?|usa|united states(?: of america)?|canada|germany|uk|united kingdom)(?=\W|$)\s+(?:applicants|residents|work authorization|only)\b",
    )
    return [line.strip() for line in re.split(r"\n+", description)
            if line.strip() and any(re.search(pattern, line, re.I) for pattern in patterns)]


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

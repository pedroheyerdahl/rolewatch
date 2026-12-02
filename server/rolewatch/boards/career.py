"""Career sites that publish structured JobPosting data."""
import json
import re
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from functools import partial
from html.parser import HTMLParser
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit

from .. import source_http
from .common import Adapter, TENANT, exact_routes, match_opening, opening_path, url_parts

_TEAMTAILOR_DOMAIN = "teamtailor.com"
_FLYLANCE_HOST = "careers.flylance.com"
_TEAMTAILOR_HOST = re.compile(rf"(?:{TENANT}\.{re.escape(_TEAMTAILOR_DOMAIN)}|{re.escape(_FLYLANCE_HOST)})")


class _JobBoardHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links, self.scripts = [], []
        self.script = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a" and attrs.get("href"):
            self.links.append(attrs["href"])
        if tag == "script" and attrs.get("type") == "application/ld+json":
            self.script = True

    def handle_endtag(self, tag):
        if tag == "script":
            self.script = False

    def handle_data(self, data):
        if self.script:
            self.scripts.append(data)


def _structured_job_detail(source, path, *, suffix="", identify=None):
    url = "https://" + urlsplit(source["url"]).hostname + path + suffix
    try:
        html = source_http.fetch(url, "text/html").decode("utf-8", errors="replace")
    except HTTPError as exc:
        if exc.code in (404, 410):
            return None
        raise
    parser = _JobBoardHTML()
    parser.feed(html)
    jobs = []
    for script in parser.scripts:
        try:
            data = json.loads(script)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            jobs.append(data)
    if len(jobs) != 1:
        raise ValueError(f"Invalid {source['kind']} posting details")
    return _structured_job(source, url, jobs[0], identify=identify)


def _structured_job(source, url, job, *, identify=None):
    kind = source["kind"]
    parts = url_parts(url)
    lead = match_opening(ADAPTERS[kind], parts, opening_path(parts)) if parts else None
    if not lead or lead[1] != source["url"] or not isinstance(job, dict) or job.get("@type") != "JobPosting":
        raise ValueError(f"Invalid {kind} posting details")
    req = lead[2]
    identifier = job.get("identifier")
    value = identifier.get("value") if isinstance(identifier, dict) else identifier
    if type(value) not in (str, int):
        raise ValueError(f"Invalid {kind} posting identifier")
    value = str(value)
    if identify:
        value = identify(url, job, req, value)
    if value != req or not job.get("title") or not job.get("description"):
        raise ValueError(f"Invalid {kind} posting identity or description")
    if isinstance(deadline := job.get("validThrough"), str):
        now = datetime.now(UTC)
        try:
            if len(deadline) == 10:
                expired = date.fromisoformat(deadline) < now.date()
            else:
                end = datetime.fromisoformat(deadline)
                expired = end.replace(tzinfo=end.tzinfo or UTC) <= now
        except ValueError:
            expired = False
        if expired:
            return None
    requirements = job.get("applicantLocationRequirements") or []
    if isinstance(requirements, dict):
        requirements = [requirements]
    places = [item.get("name") for item in requirements if isinstance(item, dict) and item.get("name")]
    screening = list(places)
    locations = job.get("jobLocation") or []
    if isinstance(locations, dict):
        locations = [locations]
    for location in locations:
        if isinstance(location, dict):
            address = location.get("address") or {}
            if isinstance(address, dict):
                label = ", ".join(str(address[k]) for k in ("addressLocality", "addressRegion", "addressCountry") if address.get(k))
                if label:
                    places.append(label)
    return {"id": req, "title": job["title"], "url": url, "description": job["description"],
            "company": job.get("hiringOrganization"), "place_labels": places, "screening_locations": screening,
            "workplaceType": "Remote" if job.get("jobLocationType") == "TELECOMMUTE" else None,
            "first_published": job.get("datePosted"), "baseSalary": job.get("baseSalary"),
            "employmentType": job.get("employmentType")}


def _teamtailor_feed(source):
    feed_url = source["url"] + ".json"
    page = feed_url
    visited = set()
    rows = []
    while page:
        if page in visited:
            raise ValueError("Repeated Teamtailor feed page")
        visited.add(page)
        feed = source_http.fetch_json(page)
        if (not isinstance(feed, dict) or not str(feed.get("version", "")).startswith("https://jsonfeed.org/version/")
                or not isinstance(feed.get("items"), list)):
            raise ValueError("Invalid Teamtailor feed")
        for item in feed["items"]:
            if not isinstance(item, dict):
                raise ValueError("Invalid Teamtailor feed item")
            row = _structured_job(source, item.get("url"), item.get("_jobposting"))
            if row is not None:
                rows.append(row)
        next_url = feed.get("next_url")
        if next_url is None:
            break
        if not isinstance(next_url, str) or not next_url:
            raise ValueError("Invalid Teamtailor feed pagination")
        page = urljoin(page, next_url)
        parts = url_parts(page)
        if not parts or parts.fragment or page.split("?", 1)[0] != feed_url:
            raise ValueError("Invalid Teamtailor feed pagination")
    return rows


def _index_targets(source, exact, *, exact_only, suffix=""):
    if not exact_only:
        index = source["url"] + suffix
        parser = _JobBoardHTML()
        parser.feed(source_http.fetch(index, "text/html").decode("utf-8"))
        listed = exact_routes(source, ADAPTERS[source["kind"]], [urljoin(index, link) for link in parser.links], strict=False)
        if not listed:
            raise ValueError(f"{source['name']} returned no recognizable opening links")
        exact.update(listed)
    return sorted(exact.values())


def _strider_id(url, job, req, value):
    return value.split("-", 1)[0]


def _career_board(kind, host, index, name, id_pattern, *, suffix="", allow_slug=False):
    def lead(parts, path):
        if parts.hostname != host or not (match := re.fullmatch(rf"/{index}/([a-z0-9][a-z0-9-]{{0,159}})", path)):
            return None
        slug = match[1]
        identifier = re.search(rf"(?:^|-)({id_pattern})$", slug)
        if not identifier and not allow_slug:
            return None
        return name, f"https://{host}/{index}", identifier[1] if identifier else slug

    def posting_identifier(url, job, req, value):
        declared = url_parts(job.get("url"))
        actual = urlsplit(url)
        if not declared or declared.hostname != actual.hostname or opening_path(declared) != opening_path(actual):
            raise ValueError(f"Invalid {kind} posting URL")
        if allow_slug and not re.fullmatch(id_pattern, req):
            # Some AgileEngine pages omit their identifier from the public URL.
            return req
        return value.casefold()

    return Adapter(
        ((host,), re.compile(rf"/({index})/?"), ""), lead=lead, salary=_salary,
        detail_targets=partial(_index_targets, suffix=suffix),
        fetch_detail=partial(_structured_job_detail, suffix=suffix, identify=posting_identifier),
    )


def structured_salary(salary):
    if not isinstance(salary, dict):
        return "Not disclosed", None
    value = salary.get("value")
    amount = value if isinstance(value, dict) else {"value": value}
    currency = str(salary.get("currency") or "").strip().upper()
    period = str(amount.get("unitText") or "").strip().upper()

    def number(field):
        try:
            n = Decimal(str(amount.get(field)))
        except InvalidOperation:
            return None
        return n if n.is_finite() and 0 < n < 10**12 else None

    low, high, fixed = (number(field) for field in ("minValue", "maxValue", "value"))
    if low and high:
        if low > high:
            return "Not disclosed", None
        label = f"{low:,f} – {high:,f}"
    elif high:
        label = f"Up to {high:,f}"
    elif low:
        label = f"From {low:,f}"
    elif fixed:
        label = f"{fixed:,f}"
    else:
        return "Not disclosed", None
    maximum = high or fixed
    annual = {"YEAR": 1, "MONTH": 12}.get(period)
    top = float(maximum * annual) if maximum and annual and currency == "USD" else None
    return " ".join(filter(None, (currency, label, period.lower()))), top


def _salary(raw):
    return structured_salary(raw.get("baseSalary"))


ADAPTERS = {
    "strider": Adapter(
        (("www.onstrider.com",), re.compile(r"/(jobs)/?"), ""),
        opening=(r"/jobs/[a-z0-9-]+-(?P<req>[0-9a-f]{8})", "https://{host}/jobs", "Strider"),
        detail_targets=_index_targets, fetch_detail=partial(_structured_job_detail, identify=_strider_id), salary=_salary,
    ),
    "teamtailor": Adapter(
        (_TEAMTAILOR_HOST, re.compile(r"/(jobs)/?"), ""),
        opening=(r"/jobs/(?P<req>\d+)(?:-[A-Za-z0-9-]+)?", "https://{host}/jobs", None),
        read_board=_teamtailor_feed, fetch_detail=_structured_job_detail, salary=_salary,
        search_domains=(_TEAMTAILOR_DOMAIN, _FLYLANCE_HOST),
    ),
    "agileengine": _career_board("agileengine", "join.agileengine.com", "open-positions", "AgileEngine", r"id\d+",
                                 suffix="/", allow_slug=True),
    "howdy": _career_board("howdy", "www.howdylatam.com", "careers", "Howdy", r"a1z[a-z0-9]{15}"),
}

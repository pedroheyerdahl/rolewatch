"""Single-feed adapters for Ashby, Greenhouse, Lever, and Workable."""
import json
import re
from datetime import UTC, datetime
from urllib.error import HTTPError
from urllib.parse import parse_qs

from .. import source_http
from .common import Adapter, extended_description, format_description, plain
from .facts import ashby_address

UNPLACED_LOCATION = re.compile(r"\W*+(?:remot[eoa]|distributed)?\W*+", re.I)
# Public posting hosts: kind, board API endpoint, path of one opening.
_OPENING = r"/([^/]+)/([a-zA-Z0-9_-]+)"
PUBLIC_FEEDS = {
    "jobs.ashbyhq.com": ("ashby", "https://api.ashbyhq.com/posting-api/job-board/{}", _OPENING),
    "jobs.lever.co": ("lever", "https://api.lever.co/v0/postings/{}", _OPENING),
    "jobs.eu.lever.co": ("lever", "https://api.eu.lever.co/v0/postings/{}", _OPENING),
    "job-boards.greenhouse.io": ("greenhouse", "https://boards-api.greenhouse.io/v1/boards/{}/jobs", r"/([^/]+)/jobs/(\d+)"),
    "apply.workable.com": ("workable", "https://apply.workable.com/api/v1/widget/accounts/{}", r"/([^/]+)/j/([A-Za-z0-9]+)"),
}
PUBLIC_FEEDS["boards.greenhouse.io"] = PUBLIC_FEEDS["job-boards.greenhouse.io"]
PUBLIC_FEEDS["you.ashbyhq.com"] = PUBLIC_FEEDS["jobs.ashbyhq.com"]


def _public_lead(kind):
    def lead(parts, path):
        """The company, board API endpoint and requisition of an opening on one of the kind's public posting hosts."""
        board_kind, endpoint, pattern = PUBLIC_FEEDS.get(parts.hostname, (None, None, None))
        if board_kind == kind and (match := re.fullmatch(pattern, path)):
            slug, requisition = match.groups()
            return slug, endpoint.format(slug), requisition.lower()
        return None
    return lead

_TURING_HOST = "careers.turing.com"
_GREENHOUSE_EMBEDDERS = {
    ("www.phdata.io", "/jobs"): "phdata",
    ("careers.cookunity.com", "/open-roles"): "cookunity",
}


def workable_shortlink_path(parts):
    """Return the posting path for a tenantless Workable job or application link."""
    if parts and parts.scheme == "https" and parts.netloc.lower() == "apply.workable.com":
        match = re.fullmatch(r"(/j/[A-Za-z0-9]+)(?:/apply)?", parts.path.rstrip("/"))
        return match[1] if match else None
    return None


def greenhouse_embed_url(parts):
    board = _GREENHOUSE_EMBEDDERS.get((parts.hostname, parts.path.rstrip("/")))
    ids = parse_qs(parts.query, keep_blank_values=True).get("gh_jid", []) if board else []
    if len(ids) == 1 and re.fullmatch(r"[0-9]+", ids[0]):
        return f"https://job-boards.greenhouse.io/{board}/jobs/{ids[0]}"
    return None


def turing_lead(parts, path):
    if parts.hostname == _TURING_HOST and (match := re.fullmatch(r"/job/(?:apply/)?(\d+)", path)):
        return {"name": "Turing", "kind": "greenhouse",
                "url": "https://boards-api.greenhouse.io/v1/boards/turing/jobs"}, match[1]
    return None


def _ashby_description(raw):
    fields = [("Role", raw.get("descriptionPlain") or raw.get("descriptionHtml")),
              ("Compensation", raw.get("compensation", {}).get("compensationTierSummary") if isinstance(raw.get("compensation"), dict) else None)]
    pay = raw.get("compensation") if isinstance(raw.get("compensation"), dict) else {}
    for tier in pay.get("compensationTiers") or []:
        if not isinstance(tier, dict) or not (title := plain(tier.get("title"))):
            continue
        for part in tier.get("components") or []:
            if not isinstance(part, dict) or part.get("compensationType") != "Salary":
                continue
            period = {"1 YEAR": "per year", "1 MONTH": "per month"}.get(part.get("interval"))
            low, high = part.get("minValue"), part.get("maxValue")
            currency = part.get("currencyCode")
            if not (period and isinstance(currency, str) and re.fullmatch(r"[A-Z]{3}", currency)
                    and type(high) in (int, float) and 0 < high < 10**12):
                continue
            if low is None:
                fields.append(("", f"{title}: up to {currency} {high} {period}"))
            elif isinstance(low, (int, float)) and 0 < low <= high:
                fields.append(("", f"{title}: {currency} {low} - {high} {period}"))
    return format_description(fields)


def _ashby_places(raw):
    places = []
    for item in [raw, *(raw.get("secondaryLocations") or [])]:
        if not isinstance(item, dict) or not isinstance(item.get("location"), str):
            continue
        label, country = item["location"], str(ashby_address(item).get("addressCountry") or "")
        # The address resolves a bare city. Beside a bare "Remote" it may only be the employer's.
        if country and country.casefold() not in label.casefold() and not UNPLACED_LOCATION.fullmatch(label):
            label = f"{label}, {country}"
        places.append(label)
    return places


def ashby_exact(board, requisition):
    """Read the exact public Ashby page, including postings missing from its board feed."""
    slug = board.rstrip("/").rsplit("/", 1)[-1]
    path = f"/{slug}/{requisition}"
    if not re.fullmatch(_OPENING, path):
        raise ValueError("Invalid Ashby requisition")
    url = f"https://jobs.ashbyhq.com{path}/application"
    try:
        page = source_http.fetch(url, "text/html", timeout=8).decode("utf-8", errors="replace")
    except HTTPError as error:
        if error.code not in (404, 410):
            raise
        error.close()
        return None
    marker = re.search(r"window\.__appData\s*=\s*", page)
    if not marker:
        raise ValueError("Missing public Ashby posting data")
    data, _ = json.JSONDecoder().raw_decode(page[marker.end():])
    raw = data.get("posting") if isinstance(data, dict) else None
    if not isinstance(raw, dict) or raw.get("id") != requisition:
        raise ValueError("Ashby page did not confirm the requested requisition")
    if raw.get("isConfidential") is True:
        return None
    if deadline := raw.get("applicationDeadline"):
        if not isinstance(deadline, str):
            raise ValueError("Invalid Ashby application deadline")
        end = datetime.fromisoformat(deadline)
        if end.replace(tzinfo=end.tzinfo or UTC) <= datetime.now(UTC):
            return None
    if not raw.get("title") or not raw.get("descriptionHtml"):
        raise ValueError("Incomplete Ashby posting")
    organization = data.get("organization")
    return {
        **raw, "jobUrl": url.removesuffix("/application"), "applyUrl": url,
        "company": organization.get("name") if isinstance(organization, dict) else None,
        "location": raw.get("locationName"), "address": raw.get("locationAddress"),
        "secondaryLocations": [{"location": name} for name in raw.get("secondaryLocationNames") or []],
    }


def _ashby_salary(raw):
    pay = raw.get("compensation") if isinstance(raw.get("compensation"), dict) else {}
    tiers = [tier for tier in pay.get("compensationTiers") or [] if isinstance(tier, dict)]
    # Named markets need the assessment model to compare every applicable tier.
    tiers = [tier for tier in tiers if not tier.get("title")] if len(tiers) == 1 else []
    parts = [part for tier in tiers for part in tier.get("components") or []
             if isinstance(part, dict) and part.get("compensationType") == "Salary"]
    top = None
    if len(parts) == 1:
        part = parts[0]
        currency, amount = part.get("currencyCode"), part.get("maxValue")
        multiplier = {"1 YEAR": 1, "1 MONTH": 12}.get(part.get("interval"))
        if (isinstance(currency, str) and re.fullmatch(r"[A-Z]{3}", currency)
                and type(amount) in (int, float) and 0 < amount < 10**12 and multiplier):
            top = (currency, amount * multiplier)
    return plain(pay.get("compensationTierSummary")) or "Not disclosed", top


def _greenhouse_places(raw):
    return [raw["location"].get("name")] if isinstance(raw.get("location"), dict) else []


def _greenhouse_salary(raw):
    ranges = []
    for pay in raw.get("pay_input_ranges") or []:
        if not isinstance(pay, dict):
            continue
        currency, low, high = (pay.get(key) for key in ("currency_type", "min_cents", "max_cents"))
        if not (isinstance(currency, str) and re.fullmatch(r"[A-Z]{3}", currency)
                and type(low) is int and type(high) is int and 0 < low <= high):
            continue
        lower, upper = (f"{cents / 100:,.2f}".removesuffix(".00") for cents in (low, high))
        amount = lower if low == high else f"{lower}–{upper}"
        ranges.append(f"{currency} {amount}")
    # The public range has no dependable period or market field.
    return " | ".join(dict.fromkeys(ranges)) or "Not disclosed", None


def _lever_places(raw):
    categories = raw.get("categories") if isinstance(raw.get("categories"), dict) else {}
    return categories.get("allLocations") or [categories.get("location")]


def _lever_salary(raw):
    top = None
    pay = raw.get("salaryRange") if isinstance(raw.get("salaryRange"), dict) else {}
    low, high = pay.get("min"), pay.get("max")
    if type(low) in (int, float) and type(high) in (int, float) and 0 < low <= high < 10**12 and high > 1:
        interval = str(pay.get("interval") or "").replace("-salary", "").replace("-", " ")
        text = f"{pay.get('currency') or ''} {low:,.0f} – {high:,.0f} {interval}".strip()
        currency = pay.get("currency")
        multiplier = {"per-year-salary": 1, "per-month-salary": 12}.get(pay.get("interval"))
        if isinstance(currency, str) and re.fullmatch(r"[A-Z]{3}", currency) and multiplier:
            top = (currency, high * multiplier)
    else:
        text = plain(raw.get("salaryDescriptionPlain") or raw.get("salaryDescription"))
        # Some employers fill the pay field with company boilerplate.
        if len(text) > 300:
            text = ""
    return text or "Not disclosed", top


def _workable_places(raw):
    return [", ".join(str(item[key]) for key in ("city", "region", "country") if item.get(key))
              for item in raw.get("locations") or [] if isinstance(item, dict)]


def _workable_openings(rows):
    """Workable repeats one shortcode for each recruiting location."""
    grouped, unkeyed = {}, []
    for row in rows:
        key = str(row.get("id") or row.get("shortcode") or "").strip().lower()
        if key:
            grouped.setdefault(key, []).append(row)
        else:
            unkeyed.append(row)
    for matches in grouped.values():
        first = matches[0]
        if len(matches) > 1:
            locations = {
                json.dumps(location, sort_keys=True, ensure_ascii=False): location
                for row in matches for location in row.get("locations") or [] if isinstance(location, dict)
            }
            first = {**first, "locations": [locations[key] for key in sorted(locations)]}
        yield first
    yield from unkeyed


def _feed_reader(query, *, rows=lambda payload: payload.get("jobs") if isinstance(payload, dict) else None, merge=None):
    """The board reader of a feed ATS: one request for every listed opening, merged where the feed repeats one."""
    def read_board(source):
        jobs = rows(source_http.fetch_json(f"{source['url']}?{query}"))
        if not isinstance(jobs, list) or not all(isinstance(raw, dict) for raw in jobs):
            raise ValueError("Invalid ATS response")
        jobs = [raw for raw in jobs if raw.get("isListed") is not False]
        return list(merge(jobs)) if merge else jobs
    return read_board


ADAPTERS = {
    "ashby": Adapter(
        (("api.ashbyhq.com",), re.compile(r"^/posting-api/job-board/([^/]+)/?$")),
        case_insensitive=True, read_board=_feed_reader("includeCompensation=true"), lead=_public_lead("ashby"), places=_ashby_places, description=_ashby_description, salary=_ashby_salary,
    ),
    "greenhouse": Adapter(
        (("boards-api.greenhouse.io",), re.compile(r"^/v1/boards/([^/]+)/jobs/?$")),
        case_insensitive=True, read_board=_feed_reader("content=true"), lead=_public_lead("greenhouse"), places=_greenhouse_places, salary=_greenhouse_salary,
    ),
    "lever": Adapter(
        (("api.lever.co", "api.eu.lever.co"), re.compile(r"^/v0/postings/([^/]+)/?$")),
        read_board=_feed_reader("mode=json", rows=lambda payload: payload), lead=_public_lead("lever"), places=_lever_places,
        description=extended_description, salary=_lever_salary,
    ),
    "workable": Adapter(
        (("apply.workable.com",), re.compile(r"^/api/v1/widget/accounts/([^/]+)/?$")),
        read_board=_feed_reader("details=true", merge=_workable_openings), lead=_public_lead("workable"), places=_workable_places,
    ),
}

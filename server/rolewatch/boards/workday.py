"""Workday listings, opening details, and shared request pacing."""
import json
import re
from contextvars import ContextVar, copy_context
from threading import Lock
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import unquote, urlsplit

from .. import source_http
from ..countries import COUNTRIES, country_code
from ..telemetry import event
from .common import (Adapter, SITE_SLUG, TENANT, add_place_fact, add_source_fact, add_workplace_fact,
                     https_parts, pages, plain)

_WORKDAY_DOMAIN = "myworkdayjobs.com"
_WORKDAY_HOST = re.compile(rf"({TENANT})\.wd[0-9]+\.{re.escape(_WORKDAY_DOMAIN)}")
_WORKDAY_POSTING = re.compile(rf"/(?:[a-z]{{2}}(?:-[A-Za-z]{{2}})?/)?({SITE_SLUG})(/job/(?:[^/?#]+/)*[^/?#]+)")

# Share one Workday request slot across tenants and workspace workers.
_WORKDAY_LOCK = Lock()
_WORKDAY_INTERVAL = 0.5
_WORKDAY_INLINE_RETRY = 15
_WORKDAY_COOLDOWN = 60
_WORKDAY_RETRY_WINDOW = 60  # One cooldown: production retries after a second one never succeeded.
_workday_retry_until = ContextVar("workday_retry_until", default=0.0)
_check_cancelled = ContextVar("workday_check_cancelled", default=None)
_workday_ready_at = 0.0


class WorkdayRateLimited(HTTPError):
    def __init__(self, url, remaining, *, attempted):
        self.attempted = attempted
        super().__init__(url, 429, f"Workday rate limited requests. Retry in {remaining:.0f} seconds.", None, None)


def _fetch_workday(request, timeout):
    global _workday_ready_at
    check_cancelled = _check_cancelled.get()
    retrying = False
    while True:
        with _WORKDAY_LOCK:
            if check_cancelled:
                check_cancelled()
            wait = _workday_ready_at - monotonic()
            inline_wait = _WORKDAY_INLINE_RETRY if retrying else _WORKDAY_INTERVAL
            if wait <= 0:
                _workday_ready_at = monotonic() + _WORKDAY_INTERVAL
                try:
                    return source_http.read_response(request, timeout)
                except HTTPError as error:
                    if error.code != 429:
                        raise
                    event("provider_failed", level="warn", provider="workday", reason="rate_limited", status=error.code)
                    with error:
                        delay = source_http.retry_after_seconds((error.headers or {}).get("Retry-After", ""), default=5)
                    wait = max(_WORKDAY_COOLDOWN if retrying else _WORKDAY_INTERVAL, delay)
                    _workday_ready_at = monotonic() + wait
                    if retrying:
                        break
                    retrying = True
                    continue
            if wait > inline_wait and (retrying or _workday_ready_at > _workday_retry_until.get()):
                break
        # Release the shared request slot while waiting and allow a cancelled run to leave early.
        sleep(min(wait, 1) if check_cancelled else wait)
    raise WorkdayRateLimited(request.full_url, wait, attempted=retrying)


def fetch_json(url, payload=None, *, timeout=25):
    request = source_http.build_request(url, "application/json", payload)
    return json.loads(_fetch_workday(request, timeout))


def request_context(check_cancelled, *, retry=False):
    context = copy_context()
    context.run(_check_cancelled.set, check_cancelled)
    if retry:
        context.run(_workday_retry_until.set, monotonic() + _WORKDAY_RETRY_WINDOW)
    return context


def _workday_lead(parts, path):
    host = parts.hostname
    if (tenant := _WORKDAY_HOST.fullmatch(host)) and (match := _WORKDAY_POSTING.fullmatch(path)):
        site, external = match.groups()
        if any(unquote(piece) in (".", "..") or re.search(r"[/\\?#]", unquote(piece)) for piece in external.split("/")[2:]):
            return None
        req = external.rsplit("/", 1)[-1].rsplit("_", 1)[-1]
        if not re.fullmatch(r"[A-Za-z0-9-]+", req):
            return None
        # Some Workday public URLs append the posting revision to a requisition.
        req = re.sub(r"^([A-Za-z]+\d+)-\d+$", r"\1", req)
        board = f"https://{host}/wday/cxs/{tenant[1]}/{site}/jobs"
        return tenant[1], board, req.lower()
    return None


def _detail_path(path):
    return _WORKDAY_POSTING.fullmatch(path)[2]


def confirmed_closures(source, exact, targets, closed):
    requisitions = {req for req, path in exact if _detail_path(path) in closed}
    if requisitions:
        parts = urlsplit(source["url"])
        site = parts.path.rsplit("/", 2)[1]
        # A live or unread alternate URL can still represent the same opening.
        for path in targets:
            if path not in closed and (lead := _workday_lead(parts, f"/{site}{path}")):
                requisitions.discard(lead[2])
    return requisitions


def _workday_targets(source, exact, *, exact_only, skip_titles=None, known_keys=()):
    targets = {_detail_path(path) for _, path in exact}
    if not exact_only:
        board = source["url"]
        candidates = {}
        # Workday reports the board total only on the first page.
        for row in pages(lambda offset: fetch_json(board, {"limit": 20, "offset": offset,
                          "searchText": "", "appliedFacets": {}}), "jobPostings", "total",
                          lambda row: row["externalPath"], first_page_total=True):
            path = row["externalPath"]
            if not isinstance(path, str) or not path.startswith("/job/"):
                raise ValueError("Invalid Workday listing path")
            candidates[path] = row.get("title") if isinstance(row.get("title"), str) else ""
        if check_cancelled := _check_cancelled.get():
            check_cancelled()
        skipped = skip_titles(candidates.values()) if skip_titles else set()
        parts, site = urlsplit(board), board.split("/")[-2]
        for path, title in candidates.items():
            if title not in skipped:
                targets.add(path)
                continue
            lead = _workday_lead(parts, f"/{site}{path}")
            if not lead or ADAPTER.posting_key("workday", board, lead[2]) in known_keys:
                targets.add(path)
    return sorted(targets)


# U.S. Workday listings use postal region abbreviations on additional sites.
_US_POSTAL_REGIONS = frozenset(
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT "
    "NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split()
)


_PRIMARY_WORKSITE = "jobPostingInfo.location, jobRequisitionLocation.country"
_ADDITIONAL_WORKSITE = "jobPostingInfo.additionalLocations["


def us_worksite_region_labels(worksites):
    if not any(site.get("source") == _PRIMARY_WORKSITE and isinstance(value := site["value"], dict)
               and country_code(value.get("country")) == "US" for site in worksites):
        return set()
    return {
        label for site in worksites
        if site.get("source", "").startswith(_ADDITIONAL_WORKSITE)
        and isinstance(value := site["value"], dict) and not value.get("country")
        and isinstance(label := value.get("label"), str)
        and label.rpartition(",")[0] and label.rpartition(",")[2].strip() in _US_POSTAL_REGIONS
    }


def location_fields(info, facts):
    primary = info.get("location")
    requisition_location = info.get("jobRequisitionLocation")
    country = requisition_location.get("country") if isinstance(requisition_location, dict) else None
    country = country or info.get("country")
    code, descriptor = (country.get("alpha2Code"), country.get("descriptor")) if isinstance(country, dict) else (None, None)
    # The country and remote type can describe just the primary worksite.
    add_place_fact(facts, "worksites", _PRIMARY_WORKSITE, primary, code or descriptor)
    country_name = (COUNTRIES["names"].get(code) if isinstance(code, str) else None) or descriptor
    places = []
    if isinstance(primary, str) and primary and isinstance(country_name, str) and country_name:
        if country_name.casefold() not in primary.casefold():
            primary = f"{primary}, {country_name}"
    if isinstance(primary, str) and primary.strip():
        places.append(plain(primary))
    additional = info.get("additionalLocations") or []
    for index, label in enumerate(additional):
        add_place_fact(facts, "worksites", f"{_ADDITIONAL_WORKSITE}{index}]", label)
        if isinstance(label, str) and label.strip():
            places.append(plain(label))
    remote_type = info.get("remoteType")
    scope = {"scope": "primary_worksite"} if additional else {}
    add_workplace_fact(facts, "jobPostingInfo.remoteType", remote_type, **scope)
    workplace = {"partially remote": "Hybrid", "hybrid": "Hybrid", "on-site": "OnSite", "onsite": "OnSite",
                 "remote": "Remote", "fully remote": "Remote"}.get(str(remote_type).casefold())
    return places, workplace if len(places) <= 1 else None


def posting_fields(raw):
    facts = {}
    add_source_fact(facts, "employment", "timeType", raw.get("timeType"))
    places, workplace = location_fields(raw["jobPostingInfo"], facts)
    return {**raw, "place_labels": places, "screening_locations": places, "workplaceType": workplace}, facts


def _workday_detail(source, path):
    board = source["url"][:-len("/jobs")]
    parts = urlsplit(board)
    site = parts.path.rsplit("/", 1)[-1]
    public_url = f"https://{parts.hostname}/{site}{path}"
    if not _workday_lead(https_parts(public_url), f"/{site}{path}"):
        raise ValueError("Invalid Workday opening path")
    try:
        data = fetch_json(board + path)
    except HTTPError as exc:
        if exc.code in (404, 410):
            exc.close()
            return None
        if exc.code == 403:
            try:
                if json.loads(exc.read(4096)).get("errorCode") == "S22":
                    return None
            except (ValueError, AttributeError):
                pass
        raise
    info = data.get("jobPostingInfo") if isinstance(data, dict) else None
    if not isinstance(info, dict):
        raise ValueError("Invalid Workday posting response")
    if info.get("posted") is False or info.get("canApply") is False:
        return None
    job_id, description = info.get("jobReqId"), info.get("jobDescription")
    if not job_id or not info.get("title") or not description:
        raise ValueError("Workday posting lacks an ID, title or description")
    return {"jobPostingInfo": info, "id": str(job_id), "title": info["title"], "url": public_url,
            "company": data.get("hiringOrganization"),
            "applyUrl": public_url + "/apply", "description": description,
            "first_published": info.get("startDate"), "timeType": info.get("timeType")}


ADAPTER = Adapter(
    (_WORKDAY_HOST, re.compile(rf"/wday/cxs/({TENANT})/{SITE_SLUG}/jobs/?"), ""),
    detail_targets=_workday_targets, fetch_detail=_workday_detail, lead=_workday_lead,
    search_domains=(_WORKDAY_DOMAIN,),
)

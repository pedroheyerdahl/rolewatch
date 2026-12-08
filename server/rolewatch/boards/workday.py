"""Workday listings, opening details, and shared request pacing."""
import json
import re
from collections import defaultdict
from contextvars import ContextVar, copy_context
from threading import Lock
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import unquote, urlsplit

from .. import source_http
from ..countries import COUNTRIES
from ..telemetry import event
from .common import (Adapter, SITE_SLUG, TENANT, add_place_fact, add_source_fact, add_workplace_fact,
                     https_parts, pages, plain)

_WORKDAY_DOMAIN = "myworkdayjobs.com"
_WORKDAY_HOST = re.compile(rf"({TENANT})\.wd[0-9]+\.{re.escape(_WORKDAY_DOMAIN)}")
_WORKDAY_POSTING = re.compile(rf"/(?:[a-z]{{2}}(?:-[A-Za-z]{{2}})?/)?({SITE_SLUG})(/job/(?:[^/?#]+/)*[^/?#]+)")

# Tenants and workspace workers share one Workday request slot per egress IP. A 429 cools down only its tenant:
# with dedicated proxy IPs Workday throttles single tenants, and a lane-wide cooldown let one stall every other.
_WORKDAY_LOCKS = {}
_WORKDAY_INTERVAL = 0.5
_WORKDAY_INLINE_RETRY = 15
_WORKDAY_COOLDOWN = 60
_WORKDAY_RETRY_WINDOW = 60  # One cooldown: production retries after a second one never succeeded.
_workday_retry_until = ContextVar("workday_retry_until", default=0.0)
_check_cancelled = ContextVar("workday_check_cancelled", default=None)
_lane_ready_at = defaultdict(float)  # Keyed by egress lane, and written only under that lane's lock.
_workday_ready_at = defaultdict(float)  # Keyed by tenant host (None for direct reads), and written only under its lane's lock.


class WorkdayRateLimited(HTTPError):
    def __init__(self, url, remaining, *, attempted):
        self.attempted = attempted
        super().__init__(url, 429, f"Workday rate limited requests. Retry in {remaining:.0f} seconds.", None, None)


def _fetch_workday(request, timeout):
    lane = source_http.egress_lane(request.full_url)
    host = urlsplit(request.full_url).hostname
    # Proxied IPs are throttled per tenant, but a direct read shares one IP, so every tenant cools down together.
    cooling = host if lane is not None else None
    check_cancelled = _check_cancelled.get()
    retrying = False
    while True:
        with _WORKDAY_LOCKS.setdefault(lane, Lock()):  # setdefault is atomic, so a lane gets one lock.
            if check_cancelled:
                check_cancelled()
            wait = max(_lane_ready_at[lane], _workday_ready_at[cooling]) - monotonic()
            inline_wait = _WORKDAY_INLINE_RETRY if retrying else _WORKDAY_INTERVAL
            if wait <= 0:
                _lane_ready_at[lane] = monotonic() + _WORKDAY_INTERVAL
                # This pacing owns the backoff, so the crawl's per-host slot must not also sleep under the lane lock.
                slot = source_http.request_slot.set(None)
                try:
                    return source_http.read_response(request, timeout)
                except HTTPError as error:
                    if error.code not in (429, 503):
                        raise
                    event("provider_failed", level="warn", provider="workday", reason="rate_limited", status=error.code,
                          host=host, lane=lane)
                    with error:
                        delay = source_http.retry_after_seconds((error.headers or {}).get("Retry-After", ""), default=5)
                    wait = max(_WORKDAY_COOLDOWN if retrying else _WORKDAY_INTERVAL, delay)
                    _workday_ready_at[cooling] = monotonic() + wait
                    if retrying:
                        break
                    retrying = True
                    continue
                finally:
                    source_http.request_slot.reset(slot)
            if wait > inline_wait and (retrying or monotonic() + wait > _workday_retry_until.get()):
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
        board = f"https://{host}/wday/cxs/{tenant[1]}/{site}/jobs"
        return tenant[1], board, _requisition(req)
    return None


def _requisition(text):
    # Some Workday public URLs append the posting revision to a requisition.
    return re.sub(r"^([A-Za-z]+\d+)-\d+$", r"\1", text).lower()


def career_sites(host, robots):
    """Board endpoints of the career sites a tenant's robots.txt lists. Workday writes one sitemap per site."""
    tenant = _WORKDAY_HOST.fullmatch(host)
    if not tenant:
        return []
    sites = re.findall(rf"^Sitemap:\s*https://{re.escape(host)}/({SITE_SLUG})/siteMap\.xml\s*$", robots, re.M | re.I)
    return [f"https://{host}/wday/cxs/{tenant[1]}/{site}/jobs" for site in dict.fromkeys(sites)]


def tenant_sites(urls):
    """Yield each Workday host among the URLs with its career site boards, reading its robots.txt once.

    Only hosts the URLs name are probed."""
    hosts = dict.fromkeys(host for url in urls if (host := urlsplit(url).hostname) and _WORKDAY_HOST.fullmatch(host))
    for host in hosts:
        try:
            # A tenant the crawl left cooling down is waited out within the retry window, not skipped.
            robots = request_context(None, retry=True).run(
                _fetch_workday, source_http.build_request(f"https://{host}/robots.txt", "text/plain"), 25)
        except (OSError, ValueError):
            yield host, []  # A tenant that is gone, throttled or unreadable registers nothing this harvest.
            continue
        yield host, career_sites(host, robots.decode("utf-8", errors="replace"))


def _target_requisition(source, path):
    parts = urlsplit(source["url"])
    lead = _workday_lead(parts, f"/{parts.path.rsplit('/', 2)[1]}{path}")
    return lead[2] if lead else path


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


def _workday_targets(source, exact, *, exact_only, skip_titles=None, known_keys=(), saved=()):
    targets = {_detail_path(path) for _, path in exact}
    if not exact_only:
        board = source["url"]
        candidates, unlinked = {}, set()
        # Workday reports the board total only on the first page.
        for row in pages(lambda offset: fetch_json(board, {"limit": 20, "offset": offset,
                          "searchText": "", "appliedFacets": {}}), "jobPostings", "total",
                          lambda row: row.get("externalPath") or json.dumps(row, sort_keys=True),
                          first_page_total=True):
            # Workday lists some requisitions with only their ID and no link.
            if "externalPath" not in row:
                unlinked.update(_requisition(value) for value in row.get("bulletFields") or () if isinstance(value, str))
                continue
            path = row["externalPath"]
            if not isinstance(path, str) or not path.startswith("/job/"):
                raise ValueError("Invalid Workday listing path")
            candidates[path] = row.get("title") if isinstance(row.get("title"), str) else ""
        # A saved opening listed without a link is still listed: its saved page decides whether it closed.
        targets.update(_detail_path(path) for requisition, path in saved if requisition in unlinked)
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


def requisition_country(info):
    """The country Workday gives for the primary location, as its path in the info and its code and name."""
    requisition_location = info.get("jobRequisitionLocation")
    country = requisition_location.get("country") if isinstance(requisition_location, dict) else None
    path = "jobRequisitionLocation.country" if country else "country"
    country = country or info.get("country")
    return (path, country.get("alpha2Code"), country.get("descriptor")) if isinstance(country, dict) else (path, None, None)


def location_fields(info, facts):
    primary = info.get("location")
    _, code, descriptor = requisition_country(info)
    # The country and remote type can describe just the primary worksite.
    add_place_fact(facts, "worksites", "jobPostingInfo.location, jobRequisitionLocation.country", primary, code or descriptor)
    country_name = (COUNTRIES["names"].get(code) if isinstance(code, str) else None) or descriptor
    places = []
    if isinstance(primary, str) and primary and isinstance(country_name, str) and country_name:
        if country_name.casefold() not in primary.casefold():
            primary = f"{primary}, {country_name}"
    if isinstance(primary, str) and primary.strip():
        places.append(plain(primary))
    additional = info.get("additionalLocations") or []
    for index, label in enumerate(additional):
        add_place_fact(facts, "worksites", f"jobPostingInfo.additionalLocations[{index}]", label)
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
    target_requisition=_target_requisition,
    search_domains=(_WORKDAY_DOMAIN,),
)

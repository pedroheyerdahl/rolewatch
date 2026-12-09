"""Workday listings, opening details, and shared request pacing."""
import json
import re
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, field
from threading import Lock
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import unquote, urlsplit

from .. import source_http
from ..countries import COUNTRIES
from ..telemetry import event
from .common import Adapter, SITE_SLUG, TENANT, https_parts, pages, plain

_WORKDAY_DOMAIN = "myworkdayjobs.com"
_WORKDAY_HOST = re.compile(rf"({TENANT})\.wd[0-9]+\.{re.escape(_WORKDAY_DOMAIN)}")
_WORKDAY_POSTING = re.compile(rf"/(?:[a-z]{{2}}(?:-[A-Za-z]{{2}})?/)?({SITE_SLUG})(/job/(?:[^/?#]+/)*[^/?#]+)")

# Workday throttles each egress IP as a whole. In production, once an IP drew 429s, every tenant read through it kept
# drawing them for as long as the crawl kept asking, so cooling down only the throttled tenant left the IP no rest.
# Each IP (lane) therefore paces itself: a 429 makes it rest, longer while 429s continue, and halves its pace, and
# each success quickens the pace a little. An IP settles just under the rate Workday allows it and sends nothing
# while it rests. Index crawls and workspace runs in one process share these lanes.
_MIN_INTERVAL = 0.5
_START_INTERVAL = 2.0  # A new process starts slow, as it does not know how long its IPs have rested.
_MAX_INTERVAL = 30.0
_SPEEDUP = 0.97  # Interval multiplier per success: about 23 successes double the pace.
_REST = 60.0
_MAX_REST = 30 * 60.0
INLINE_WAIT = 15  # The longest rest a workspace read waits out before deferring the board to a later pass.
RETRY_WAIT = 60  # A deferred board's second pass waits out rests for this long in all.
_PACE_REPORT_SECONDS = 300
_max_wait = ContextVar("workday_max_wait", default=INLINE_WAIT)  # None waits as long as the lane rests.
_deadline = ContextVar("workday_deadline", default=None)  # No request in the context waits for a rest past it.
_check_cancelled = ContextVar("workday_check_cancelled", default=None)
_stop_when = ContextVar("workday_stop_when", default=None)


@dataclass
class _Lane:
    lock: Lock = field(default_factory=Lock)
    interval: float = _START_INTERVAL
    ready_at: float = 0.0
    rest: float = 0.0
    rest_until: float = 0.0  # When the lane's latest rest ends.
    ok: int = 0
    throttled: int = 0
    reported_at: float = 0.0


_lanes = {}
_lanes_lock = Lock()


def _lane(lane_id):
    with _lanes_lock:
        return _lanes.setdefault(lane_id, _Lane())


class WorkdayRateLimited(HTTPError):
    def __init__(self, url, remaining, *, attempted):
        self.attempted = attempted  # Whether this request drew a 429, rather than finding its lane already resting.
        super().__init__(url, 429, f"Workday rate limited requests. Retry in {remaining:.0f} seconds.", None, None)


class WorkdayStopped(WorkdayRateLimited):
    """The crawl run that made the request ended, so the read keeps what it fetched as a partial read."""

    def __init__(self, url):
        self.attempted = False
        HTTPError.__init__(self, url, 429, "Workday reads stopped as the crawl run ended.", None, None)


def stop_when(stopped):
    """Make this context's Workday requests raise WorkdayStopped once stopped() is true."""
    _stop_when.set(stopped)


def _report(lane, lane_id, now):
    """Log a lane's pace every few minutes while it sends requests, so its settled rate can be read from the logs."""
    if now - lane.reported_at >= _PACE_REPORT_SECONDS:
        event("workday_pace", lane=lane_id, ok=lane.ok, throttled=lane.throttled,
              interval_s=round(lane.interval, 2), rest_s=round(lane.rest))
        lane.ok = lane.throttled = 0
        lane.reported_at = now


def _fetch_workday(request, timeout):
    lane_id = source_http.egress_lane(request.full_url)
    lane, host = _lane(lane_id), urlsplit(request.full_url).hostname
    check_cancelled, max_wait, deadline, stopped = (_check_cancelled.get(), _max_wait.get(), _deadline.get(),
                                                    _stop_when.get())
    attempted = False
    while True:
        with lane.lock:
            if check_cancelled:
                check_cancelled()
            if stopped and stopped():
                raise WorkdayStopped(request.full_url)
            now = monotonic()
            # Only a rest gives up the board. Every caller waits its turn at the lane's pace.
            if ((max_wait is not None and lane.rest_until - now > max_wait)
                    or (deadline is not None and lane.rest_until > deadline)):
                raise WorkdayRateLimited(request.full_url, lane.rest_until - now, attempted=attempted)
            wait = lane.ready_at - now
            if wait <= 0:
                sent_at, lane.ready_at = now, now + lane.interval
        if wait > 0:
            # Waiting holds no lock, and a cancelled run leaves within a second.
            sleep(min(wait, 1) if check_cancelled else wait)
            continue
        # This pacing owns the backoff, so the crawl's per-host slot must not also back off.
        slot = source_http.request_slot.set(None)
        try:
            body = source_http.read_response(request, timeout)
        except HTTPError as error:
            # A 503 is a tenant's outage, not throttling, so it fails only this request.
            if error.code != 429:
                raise
            with error:
                retry_after = source_http.retry_after_seconds((error.headers or {}).get("Retry-After", ""), default=0)
            event("provider_failed", level="warn", provider="workday", reason="rate_limited", status=error.code,
                  host=host, lane=lane_id)
            attempted = True
            with lane.lock:
                now = monotonic()
                lane.throttled += 1
                # A response counts toward the pace only if its request was sent after the latest rest ended. 429s for
                # requests already in flight when the lane began to rest do not lengthen it again.
                if sent_at >= lane.rest_until:
                    lane.rest = min(_MAX_REST, max(_REST, lane.rest * 2))
                    lane.interval = min(_MAX_INTERVAL, lane.interval * 2)
                    lane.rest_until = now + max(lane.rest, min(retry_after, _MAX_REST))
                    lane.ready_at = max(lane.ready_at, lane.rest_until)
                _report(lane, lane_id, now)
            continue
        finally:
            source_http.request_slot.reset(slot)
        with lane.lock:
            lane.ok += 1
            if sent_at >= lane.rest_until:
                lane.interval = max(_MIN_INTERVAL, lane.interval * _SPEEDUP)
                lane.rest /= 2
            _report(lane, lane_id, monotonic())
        return body


def fetch_json(url, payload=None, *, timeout=25):
    request = source_http.build_request(url, "application/json", payload)
    return json.loads(_fetch_workday(request, timeout))


def request_context(check_cancelled, *, max_wait=INLINE_WAIT, wait_in_all=None):
    """A context whose Workday requests check check_cancelled and raise WorkdayRateLimited when their lane rests
    longer than max_wait seconds (None: never), or past wait_in_all seconds from now, which all its requests share."""
    context = copy_context()
    context.run(_check_cancelled.set, check_cancelled)
    context.run(_max_wait.set, max_wait)
    context.run(_deadline.set, None if wait_in_all is None else monotonic() + wait_in_all)
    return context


def _workday_lead(parts, path, *, exact=False):
    host = parts.hostname
    if (tenant := _WORKDAY_HOST.fullmatch(host)) and (match := _WORKDAY_POSTING.fullmatch(path)):
        site, external = match.groups()
        if any(unquote(piece) in (".", "..") or re.search(r"[/\\?#]", unquote(piece)) for piece in external.split("/")[2:]):
            return None
        req = external.rsplit("/", 1)[-1].rsplit("_", 1)[-1]
        if not re.fullmatch(r"[A-Za-z0-9-]+", req):
            return None
        board = f"https://{host}/wday/cxs/{tenant[1]}/{site}/jobs"
        return tenant[1], board, req.lower() if exact else _requisition(req)
    return None


def _requisition(text):
    # Some Workday public URLs append the posting revision to a requisition. Others write requisitions such as
    # JR26-51933 in the same shape, so the shortened ID only finds crawl targets and never identifies an opening.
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
            # A lane the crawl left resting is waited out for one rest, not skipped.
            robots = request_context(None, max_wait=RETRY_WAIT).run(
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


def location_fields(info):
    primary = info.get("location")
    _, code, descriptor = requisition_country(info)
    country_name = (COUNTRIES["names"].get(code) if isinstance(code, str) else None) or descriptor
    places = []
    if isinstance(primary, str) and primary and isinstance(country_name, str) and country_name:
        if country_name.casefold() not in primary.casefold():
            primary = f"{primary}, {country_name}"
    if isinstance(primary, str) and primary.strip():
        places.append(plain(primary))
    additional = info.get("additionalLocations") or []
    for label in additional:
        if isinstance(label, str) and label.strip():
            places.append(plain(label))
    remote_type = info.get("remoteType")
    workplace = {"partially remote": "Hybrid", "hybrid": "Hybrid", "on-site": "OnSite", "onsite": "OnSite",
                 "remote": "Remote", "fully remote": "Remote"}.get(str(remote_type).casefold())
    return places, workplace if len(places) <= 1 else None


def posting_fields(raw):
    places, workplace = location_fields(raw["jobPostingInfo"])
    return {**raw, "place_labels": places, "screening_locations": places, "workplaceType": workplace}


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
    url_requisition=lambda parts, path: (lead := _workday_lead(parts, path, exact=True)) and lead[2],
    target_requisition=_target_requisition,
    search_domains=(_WORKDAY_DOMAIN,),
)

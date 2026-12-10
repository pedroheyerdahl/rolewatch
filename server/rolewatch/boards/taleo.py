"""Taleo career sections: the job board search API and the description on each job page."""
import contextlib
import json
import re
from urllib.parse import parse_qs, unquote, urlsplit

from .. import source_http
from .common import Adapter, TENANT, format_description

_DOMAIN = "taleo.net"
_HOST = re.compile(rf"(?:{TENANT})\.{re.escape(_DOMAIN)}")
_SECTION = r"[A-Za-z0-9_.-]{1,60}"
_DETAIL_PATH = re.compile(rf"/careersection/({_SECTION})/jobdetail\.ftl")
_JOB = re.compile(r"[A-Za-z0-9-]{1,40}")
_PORTAL = re.compile(r"portalNo:\s*'(\d{1,20})'")
_JS_STRING = re.compile(r"'((?:[^'\\]|\\.)*)'")
# Each description field on the job page is URL-encoded behind this marker.
_ENCODED = "!*!"


def _lead(parts, path):
    if _HOST.fullmatch(parts.hostname) and (match := _DETAIL_PATH.fullmatch(path)):
        job = parse_qs(parts.query).get("job", [""])[0]
        if _JOB.fullmatch(job):
            return (parts.hostname.split(".")[0], f"https://{parts.hostname}/careersection/{match[1]}/jobsearch.ftl",
                    job.lower())
    return None


def _section(source):
    parts = urlsplit(source["url"])
    return parts.hostname, parts.path.split("/")[2]


def _listing(source):
    host, _ = _section(source)
    portal = _PORTAL.search(source_http.fetch(f"{source['url']}?lang=en", "text/html").decode("utf-8", errors="replace"))
    if not portal:
        raise ValueError("Taleo career section has no job board portal")
    page, last, seen = 1, 1, {}
    # The count includes requisitions the section hides, so pages run short and the count bounds the pages to read.
    while page <= last:
        request = source_http.build_request(
            f"https://{host}/careersection/rest/jobboard/searchjobs?lang=en&portal={portal[1]}", "application/json",
            {"fieldData": {"fields": {"KEYWORD": "", "LOCATION": ""}, "valid": True}, "pageNo": page})
        request.add_header("tz", "GMT+00:00")  # The API answers 500 without a time zone.
        payload = json.loads(source_http.read_response(request, 25))
        rows = payload.get("requisitionList") if isinstance(payload, dict) else None
        paging = payload.get("pagingData") if isinstance(payload, dict) else None
        if (not isinstance(rows, list) or not isinstance(paging, dict) or not isinstance(paging.get("totalCount"), int)
                or not isinstance(paging.get("pageSize"), int) or paging["pageSize"] < 1):
            raise ValueError("Invalid Taleo job board response")
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("contestNo"), str) or not _JOB.fullmatch(row["contestNo"]):
                raise ValueError("Invalid Taleo job board response")
            seen[row["contestNo"]] = row
        last = -(-paging["totalCount"] // paging["pageSize"])
        page += 1
    return seen


def _locations(row):
    places = []
    for index in row.get("locationsColumns") or []:
        value = row["column"][index] if isinstance(index, int) and index < len(row.get("column") or []) else None
        with contextlib.suppress(TypeError, ValueError):
            value = json.loads(value)
        places += [place for place in (value if isinstance(value, list) else [value]) if isinstance(place, str)]
    return tuple(places)


def _targets(source, exact, *, exact_only):
    """Each target is a job number with the locations the board lists for it, which the job page does not mark."""
    targets = {req: (req, ()) for req in exact}
    if not exact_only:
        targets.update((job.lower(), (job, _locations(row))) for job, row in _listing(source).items())
    return sorted(targets.values())


def _detail(source, target):
    job, places = target
    host, section = _section(source)
    url = f"https://{host}/careersection/{section}/jobdetail.ftl?job={job}"
    html = source_http.fetch(f"{url}&lang=en", "text/html").decode("utf-8", errors="replace")
    if "'requisitionUnavailableInterface'" in html:
        return None  # Taleo answers 200 with this notice once a job closes.
    fields = re.search(r"api\.fillList\('requisitionDescriptionInterface', 'descRequisition', \[(.*?)\]\);", html, re.S)
    values = [value.replace("\\'", "'") for value in _JS_STRING.findall(fields[1])] if fields else []
    descriptions = [unquote(value[len(_ENCODED):]) for value in values if value.startswith(_ENCODED)]
    # The page lists the job number next to the title.
    position = next((index for index, value in enumerate(values) if index and value.lower() == job.lower()), None)
    title = values[position - 1] if position else None
    if not title or not descriptions:
        raise ValueError("Invalid Taleo posting details")
    return {"id": job, "title": title, "url": url, "place_labels": list(places),
            "description": format_description([("Role", text) for text in descriptions])}


ADAPTER = Adapter(
    (_HOST, re.compile(rf"/careersection/({_SECTION})/jobsearch\.ftl"), ""),
    lead=_lead, detail_targets=_targets, fetch_detail=_detail, search_domains=(_DOMAIN,),
    target_requisition=lambda _source, target: target[0].lower(),
)

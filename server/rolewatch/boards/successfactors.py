"""SAP SuccessFactors career portals, read from the XML job feed each portal serves."""
import re
import xml.etree.ElementTree as ET
from datetime import datetime
from urllib.parse import parse_qs, urlsplit

from .. import source_http
from .common import Adapter, format_description

_DOMAINS = ("successfactors.com", "successfactors.eu")
_HOST = re.compile(r"career\d{0,2}\.successfactors\.(?:com|eu)")
_COMPANY = r"[A-Za-z0-9_]{1,40}"
# Some portals emit an element with an empty name, which no XML parser accepts.
_NAMELESS = re.compile(rb"<>[^<]*</>")


def _lead(parts, path):
    query = parse_qs(parts.query)
    company, req = query.get("company", [""])[0], query.get("career_job_req_id", [""])[0]
    if (_HOST.fullmatch(parts.hostname) and path == "/career" and re.fullmatch(_COMPANY, company)
            and req.isdecimal() and len(req) <= 20):
        return company, f"https://{parts.hostname}/career?company={company}", req
    return None


def _text(job, tag):
    node = job.find(tag)
    return (node.text or "").strip() if node is not None else ""


def _published(value):
    try:
        return datetime.strptime(value, "%m/%d/%Y").date().isoformat()
    except ValueError:
        return None


def _read_board(source):
    parts = urlsplit(source["url"])
    body = source_http.fetch(f"{source['url']}&career_ns=job_listing_summary&resultType=XML", "application/xml")
    try:
        root = ET.fromstring(_NAMELESS.sub(b"", body))
    except ET.ParseError as exc:
        raise ValueError("Invalid SuccessFactors job feed") from exc
    if root.tag != "Job-Listing":
        raise ValueError("Invalid SuccessFactors job feed")
    rows = []
    for job in root.findall("Job"):
        req, title, description = _text(job, "ReqId"), _text(job, "JobTitle"), _text(job, "Job-Description")
        if not req.isdecimal() or not title or not description:
            raise ValueError("SuccessFactors job lacks an ID, title or description")
        # Each portal names its own fields, so they reach screening as labeled text.
        fields = "\n".join(f"{_text(field, 'label')}: {_text(field, 'value')}" for field in job
                            if field.find("label") is not None and _text(field, "value"))
        rows.append({"id": req, "title": title,
                     "url": f"https://{parts.hostname}/career?career_ns=job_listing&{parts.query}&career_job_req_id={req}",
                     "description": format_description([("Role", description), ("Details", fields)]),
                     "first_published": _published(_text(job, "Posted-Date"))})
    return rows


ADAPTER = Adapter(
    (_HOST, re.compile(rf"/career\?company=({_COMPANY})"), ""),
    lead=_lead, read_board=_read_board, search_domains=_DOMAINS, query_route=True,
)

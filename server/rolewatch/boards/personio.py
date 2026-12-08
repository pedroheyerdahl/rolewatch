"""Personio career-site XML feed."""
import re
from urllib.parse import urlsplit
from xml.etree import ElementTree

from .. import source_http
from .common import Adapter, TENANT, format_description, range_pay

_HOST = re.compile(rf"({TENANT})\.jobs\.personio\.(?:de|com)")


def _text(node, path):
    value = node.findtext(path)
    return value.strip() if value and value.strip() else None


def _read_board(source):
    try:
        root = ElementTree.fromstring(source_http.fetch(source["url"], "application/xml"))
    except ElementTree.ParseError as exc:
        raise ValueError("Invalid Personio feed") from exc
    if root.tag != "workzag-jobs":
        raise ValueError("Invalid Personio feed")
    host = urlsplit(source["url"]).hostname
    rows = []
    for position in root.findall("position"):
        identifier, title = _text(position, "id"), _text(position, "name")
        if not identifier or not identifier.isdecimal() or not title:
            raise ValueError("Invalid Personio position")
        salary = position.find("salaryInformation")
        rows.append({
            "id": identifier, "title": title, "url": f"https://{host}/job/{identifier}",
            "subcompany": _text(position, "subcompany"), "department": _text(position, "department"),
            "office": _text(position, "office"),
            "additionalOffices": [office.text.strip() for office in position.findall("additionalOffices/office")
                                  if office.text and office.text.strip()],
            "descriptions": [(_text(item, "name"), _text(item, "value"))
                             for item in position.findall("jobDescriptions/jobDescription")],
            "employmentType": _text(position, "employmentType"), "timeType": _text(position, "schedule"),
            "salaryInformation": {child.tag: child.text.strip() for child in salary if child.text and child.text.strip()}
                                 if salary is not None else None,
            "first_published": _text(position, "createdAt"),
        })
    return rows


def places(raw):
    return [raw.get("office"), *raw.get("additionalOffices", [])]


def _salary(raw):
    pay = raw.get("salaryInformation") or {}
    return range_pay(pay.get("min"), pay.get("max"), pay.get("currencyCode"), pay.get("type"))


ADAPTER = Adapter(
    (_HOST, re.compile(r"/(xml)/?"), ""),
    opening=(r"/job/(?P<req>\d+)", "https://{host}/xml", None),
    read_board=_read_board, places=places, salary=_salary,
    description=lambda raw: format_description([(name or "Details", value) for name, value in raw.get("descriptions", [])]),
    search_domains=("jobs.personio.de", "jobs.personio.com"),
)

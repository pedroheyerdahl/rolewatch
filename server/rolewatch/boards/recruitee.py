"""Recruitee career-site offers feed."""
import re
from urllib.parse import urlsplit

from .. import source_http
from .common import Adapter, TENANT, format_description, range_pay

_HOST = re.compile(rf"({TENANT})\.recruitee\.com")
_SLUG = r"[a-z0-9][a-z0-9-]{0,199}"


def _read_board(source):
    payload = source_http.fetch_json(source["url"])
    offers = payload.get("offers") if isinstance(payload, dict) else None
    if not isinstance(offers, list) or not all(isinstance(row, dict) for row in offers):
        raise ValueError("Invalid Recruitee offers response")
    host = urlsplit(source["url"]).hostname
    rows = []
    for row in offers:
        if row.get("status") != "published":
            continue
        slug = row.get("slug")
        if not isinstance(slug, str) or not re.fullmatch(_SLUG, slug) or not row.get("title"):
            raise ValueError("Invalid Recruitee offer")
        workplace = next((label for field, label in (("remote", "Remote"), ("hybrid", "Hybrid"), ("on_site", "OnSite"))
                          if row.get(field) is True), None)
        # The feed's careers_url can sit on the employer's domain. The tenant host keeps the opening on this board.
        rows.append({**row, "id": slug, "url": f"https://{host}/o/{slug}", "workplaceType": workplace,
                     "employmentType": row.get("employment_type_code"), "first_published": row.get("published_at")})
    return rows


def places(raw):
    labels = []
    for location in raw.get("locations") or []:
        if isinstance(location, dict) and isinstance(name := location.get("name"), str):
            country = location.get("country")
            labels.append(f"{name}, {country}" if isinstance(country, str) and country and country not in name else name)
    return labels


def pay(raw):
    salary = raw.get("salary") if isinstance(raw.get("salary"), dict) else {}
    return {key: salary[key] for key in ("min", "max", "period", "currency") if salary.get(key) not in (None, "", "0")}


def _salary(raw):
    terms = pay(raw)
    return range_pay(terms.get("min"), terms.get("max"), terms.get("currency"), terms.get("period"))


ADAPTER = Adapter(
    (_HOST, re.compile(r"/api/(offers)/?"), ""),
    opening=(rf"/o/(?P<req>{_SLUG})", "https://{host}/api/offers", None),
    read_board=_read_board, places=places, salary=_salary,
    description=lambda raw: format_description([("Role", raw.get("description")),
                                                ("Requirements", raw.get("requirements"))]),
    search_domains=("recruitee.com",),
)

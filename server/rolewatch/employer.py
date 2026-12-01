"""Headquarters evidence from a hiring employer's own public pages."""
import logging
import os
import re
from functools import lru_cache
from time import time
from urllib.parse import urlsplit

from . import exa_client
from .collector import anonymous_employer, ats_lead, employer_headquarters, validate_source
from .web_postings import domain_matches_employer, public_url, registrable_domain

LOG = logging.getLogger(__name__)


def company_profile_matches(url, company):
    parts = urlsplit(url)
    match = re.fullmatch(r"/company/([a-z0-9-]+)/?", parts.path, re.I)
    if not match or (parts.hostname != "linkedin.com" and not parts.hostname.endswith(".linkedin.com")):
        return False
    slug = re.sub(r"-(?:inc|llc|ltd)$", "", match[1], flags=re.I)
    return re.sub(r"[^a-z0-9]", "", slug.casefold()) == re.sub(r"[^a-z0-9]", "", company.casefold())


def _links_to_employer(text, domain, board):
    for value in re.findall(r"""https://[^\s()<>"\]]+""", text):
        url = public_url(value.rstrip(".,;"))
        if not url:
            continue
        if domain and registrable_domain(url) == domain:
            return True
        if board:
            lead = ats_lead(url)
            if lead and lead[0]["url"] == board[1]:
                return True
            try:
                if validate_source(board[0], url) == board[1]:
                    return True
            except ValueError:
                pass
    return False


@lru_cache(maxsize=512)
def _lookup(company, domain, board, _day):
    try:
        result = exa_client.post("search", {
            "query": f"{company} company headquarters address and official careers site",
            "type": "auto", "numResults": 6,
            "contents": {"text": {"maxCharacters": 12000}},
        })
    except exa_client.ExaError as exc:
        LOG.warning("Employer verification unavailable: %s", exc)
        return None
    evidence = []
    for item in result["results"][:6]:
        if not isinstance(item, dict):
            continue
        url = public_url(item.get("url"))
        text = item.get("text")
        if not url or not isinstance(text, str):
            continue
        if company_profile_matches(url, company):
            linked = _links_to_employer(text, domain, board if not domain else None)
        elif domain:
            linked = registrable_domain(url) == domain
        else:
            linked = domain_matches_employer(url, company) and _links_to_employer(text, None, board)
        if linked and (proof := employer_headquarters(text, company))[0]:
            evidence.append((*proof, url))
    return evidence[0] if len({country for country, _, _ in evidence}) == 1 else None


def employer_binding(posting):
    """Identify the publication or board that any external proof must belong to."""
    company = posting.get("employer_name", posting.get("company", "")).strip()
    company = re.sub(r"(?:\.(?:com|net|io)|[ ,]+(?:inc|llc|ltd)\.?)$", "", company, flags=re.I)
    url = public_url(posting.get("url"))
    application = public_url(posting.get("application_url"))
    domain = registrable_domain(url) if url and domain_matches_employer(url, company) else None
    lead = ats_lead(url) or ats_lead(application)
    if not company or (not domain and not lead):
        return None
    board = (lead[0]["kind"], lead[0]["url"]) if lead else None
    return company, domain, board


def verify_employer(posting):
    if not os.getenv("EXA_API_KEY", "").strip() or anonymous_employer(posting.get("description", "")):
        return None
    if binding := employer_binding(posting):
        return _lookup(*binding, int(time()) // 86400)

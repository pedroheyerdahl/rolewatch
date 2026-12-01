"""Headquarters evidence from a hiring employer's own public pages."""
import os
import re
from functools import lru_cache
from urllib.parse import urlsplit

from . import exa_client
from .collector import anonymous_employer, employer_headquarters
from .web_postings import domain_matches_employer, public_url


def company_profile_matches(url, company):
    parts = urlsplit(url)
    match = re.fullmatch(r"/company/([a-z0-9-]+)/?", parts.path, re.I)
    if not match or (parts.hostname != "linkedin.com" and not parts.hostname.endswith(".linkedin.com")):
        return False
    slug = re.sub(r"-(?:inc|llc|ltd)$", "", match[1], flags=re.I)
    return re.sub(r"[^a-z0-9]", "", slug.casefold()) == re.sub(r"[^a-z0-9]", "", company.casefold())


@lru_cache(maxsize=512)
def _lookup(company):
    result = exa_client.post("search", {
        "query": f"{company} company headquarters address, official website or LinkedIn company profile",
        "type": "auto", "numResults": 6,
        "contents": {"text": {"maxCharacters": 12000}},
    })
    evidence = []
    for item in result["results"][:6]:
        if not isinstance(item, dict):
            continue
        url = public_url(item.get("url"))
        text = item.get("text")
        if url and isinstance(text, str) and (domain_matches_employer(url, company) or company_profile_matches(url, company)):
            country, quote = employer_headquarters(text, company)
            if country:
                evidence.append((country, quote, url))
    return evidence[0] if len({country for country, _, _ in evidence}) == 1 else None


def verify_employer(posting):
    company = posting.get("employer_name", posting.get("company", "")).strip()
    company = re.sub(r"(?:\.(?:com|net|io)|[ ,]+(?:inc|llc|ltd)\.?)$", "", company, flags=re.I)
    if not company or not os.getenv("EXA_API_KEY", "").strip() or anonymous_employer(posting.get("description", "")):
        return None
    return _lookup(company)

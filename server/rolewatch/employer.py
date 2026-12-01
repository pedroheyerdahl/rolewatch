"""Find public evidence tied to the same employer as the job posting."""
import logging
import os
import re
from functools import lru_cache
from time import time

from . import exa_client
from .collector import ats_lead
from .web_postings import domain_matches_employer, employer_brand, public_url, registrable_domain

LOG = logging.getLogger(__name__)
_OFFICIAL_BOARD_DOMAINS = {"https://boards-api.greenhouse.io/v1/boards/inter/jobs": "inter.co"}


def linked_employer(text, board_url):
    for value in re.findall(r'https://[^\s()<>"\]]+', text):
        match = ats_lead(value.rstrip(".,;"))
        if match and match[0]["url"] == board_url:
            return True
    return False


@lru_cache(maxsize=256)
def _research(query, official_domain, board_url, company, _day):
    try:
        found = exa_client.post("search", {
            "query": query, "type": "auto", "numResults": 8,
            "contents": {"text": {"maxCharacters": 4500}, "highlights": True},
            **({"includeDomains": [official_domain]} if official_domain else {}),
        })
    except exa_client.ExaError as error:
        LOG.warning("Employer research unavailable: %s", error)
        return ()

    sources = []
    brand = employer_brand(company)
    for page in found["results"][:8]:
        if not isinstance(page, dict) or not (url := public_url(page.get("url"))):
            continue
        text = page.get("text")
        if not isinstance(text, str) or not (site := registrable_domain(url)):
            continue
        site_brand = site.partition(".")[0].replace("-", "")
        same_brand = domain_matches_employer(url, company) or (
            len(site_brand) >= 4 and site_brand in brand and linked_employer(text, board_url))
        if site == official_domain or (not official_domain and board_url and same_brand):
            highlights = page.get("highlights")
            excerpts = [item for item in highlights if isinstance(item, str)][:3] if isinstance(highlights, list) else []
            sources.append({"url": url, "text": "\n\n".join(excerpts)[:3000] + "\n\n" + text[:4500]})
    return tuple(sources)


def research(posting, residence_country, *, need_remote, need_employer, employer_name=None):
    if not os.getenv("EXA_API_KEY", "").strip():
        return ()
    url = public_url(posting.get("url"))
    board = ats_lead(url)
    company = (employer_name or posting.get("company", "")).strip()
    if not url or not company:
        return ()
    # The web verifier binds custom URLs to the employer domain. ATS domains belong to the board provider.
    if board:
        official = _OFFICIAL_BOARD_DOMAINS.get(board[0]["url"])
    else:
        official = registrable_domain(url) if posting["key"].startswith("web:") else None
    if not (official or board):
        return ()
    questions = []
    if need_employer:
        questions.append(f'{company} official company headquarters main office address corporate contact')
    if need_remote:
        questions.append(f'{company} careers {posting["title"]} hiring locations remote work from {residence_country}')
    sources = {}
    for query in questions:
        sources.update((source["url"], source) for source in
                       _research(query, official, board[0]["url"] if board else None, company, int(time()) // 86400))
    return tuple(sources.values())[:8]

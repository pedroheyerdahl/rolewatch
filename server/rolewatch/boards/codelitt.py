"""Codelitt's employer-owned public careers board."""
import re

from bs4 import BeautifulSoup

from .. import source_http
from .common import Adapter, extended_description, plain

_HOST = 'hirelitt.codelitt.dev'
_OPENING = re.compile(r'/careers/(?P<req>[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})')


def _listing(html):
    """The openings the board page links, with each one's title and location."""
    return [{'id': _OPENING.fullmatch(link['href'])['req'],
             'title': ''.join(h3.get_text() for h3 in link.find_all('h3')),
             'location': ''.join(p.get_text() for p in link.find_all('p'))}
            for link in BeautifulSoup(html, 'html.parser').find_all('a', href=True) if _OPENING.fullmatch(link['href'])]


def _read_board(source):
    board = source['url']
    rows = _listing(source_http.fetch_text(board))
    # A changed or empty page cannot safely prove every previous job was removed.
    if not rows or any(not row['title'].strip() for row in rows):
        raise ValueError('Codelitt listing is empty or unrecognized')
    openings = []
    for row in rows:
        url = board + '/' + row['id']
        page = BeautifulSoup(source_http.fetch_text(url), 'html.parser')
        text = plain(page.select_one('article[aria-label="Job description"]'))
        if not text:
            raise ValueError('Codelitt opening has no recognized description')
        apply_path = '/careers/' + row['id'] + '/apply'
        openings.append({'id': row['id'], 'title': row['title'].strip(), 'url': url,
                         'description': text, 'place_labels': [row['location'].strip()],
                         'application_url': url + '/apply'
                         if page.find('a', href=apply_path) else None})
    return openings


ADAPTER = Adapter(
    ((_HOST,), re.compile(r"/(careers)/?")),
    opening=(_OPENING.pattern, f"https://{_HOST}/careers", "Codelitt"),
    read_board=_read_board, description=extended_description,
)

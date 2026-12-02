"""Codelitt's employer-owned public careers board."""
from html.parser import HTMLParser
import re

from .. import source_http
from .common import Adapter, extended_description, plain

_HOST = 'hirelitt.codelitt.dev'
_OPENING = re.compile(r'/careers/(?P<req>[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})')


class Listing(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.current = None
        self.field = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'a' and (match := _OPENING.fullmatch(attrs.get('href', ''))):
            self.current = {'id': match['req'], 'title': '', 'location': ''}
        elif self.current and tag in ('h3', 'p'):
            self.field = 'title' if tag == 'h3' else 'location'

    def handle_data(self, data):
        if self.current and self.field:
            self.current[self.field] += data

    def handle_endtag(self, tag):
        if tag in ('h3', 'p'):
            self.field = None
        elif tag == 'a' and self.current:
            self.rows.append(self.current)
            self.current = None


class Description(HTMLParser):
    def __init__(self):
        super().__init__()
        self.active = False
        self.parts = []
        self.links = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'a':
            self.links.append(attrs.get('href', ''))
        if tag == 'article' and attrs.get('aria-label') == 'Job description':
            self.active = True
        if self.active and tag in ('p', 'li', 'h1', 'h2', 'h3', 'br'):
            self.parts.append('\n')

    def handle_data(self, data):
        if self.active:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag == 'article':
            self.active = False


def _page(url):
    return source_http.fetch(url, 'text/html').decode('utf-8')


def _read_board(source):
    board = source['url']
    listing = Listing()
    listing.feed(_page(board))
    # A changed or empty page cannot safely prove every previous job was removed.
    if not listing.rows or any(not row['title'].strip() for row in listing.rows):
        raise ValueError('Codelitt listing is empty or unrecognized')
    rows = []
    for row in listing.rows:
        url = board + '/' + row['id']
        description = Description()
        description.feed(_page(url))
        text = plain(''.join(description.parts))
        if not text:
            raise ValueError('Codelitt opening has no recognized description')
        apply_path = '/careers/' + row['id'] + '/apply'
        raw = {'id': row['id'], 'title': row['title'].strip(), 'url': url,
               'description': text, 'place_labels': [row['location'].strip()],
               'application_url': url + '/apply' if apply_path in description.links else None}
        rows.append(raw)
    return rows


ADAPTER = Adapter(
    ((_HOST,), re.compile(r"/(careers)/?"), ""),
    opening=(_OPENING.pattern, f"https://{_HOST}/careers", "Codelitt"),
    read_board=_read_board, description=extended_description,
)

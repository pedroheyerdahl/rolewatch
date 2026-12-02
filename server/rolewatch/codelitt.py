"""Codelitt's employer-owned public careers board."""
from html.parser import HTMLParser
import re

kind = 'codelitt'
_HOST = 'hirelitt.codelitt.dev'
BOARD = f'https://{_HOST}/careers'
route = ((_HOST,), re.compile(r'/(careers)/?'), '')
_OPENING = re.compile(r'/careers/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})')


def lead(parts, path):
    if parts.hostname == _HOST and (match := _OPENING.fullmatch(path)):
        return {'name': 'Codelitt', 'kind': kind, 'url': BOARD}, match[1]
    return None


def places(raw):
    from .collector import _clean_places

    return _clean_places(raw.get('place_labels', []))


def screening_locations(raw, labels):
    return raw.get('screening_locations') or labels


def description(raw):
    from .collector import _extended_description

    return _extended_description(raw)


def salary(raw, residence):
    return 'Not disclosed', None


class Listing(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.current = None
        self.field = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'a' and (match := _OPENING.fullmatch(attrs.get('href', ''))):
            self.current = {'id': match.group(1), 'title': '', 'location': ''}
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


def _fetch(url, accept):
    from .collector import _fetch as fetch

    return fetch(url, accept)


def _page(url):
    body = _fetch(url, 'text/html')
    return body.decode('utf-8') if isinstance(body, bytes) else body


def collect(source, **_):
    from .collector import _normalize, _plain

    if source.get('kind') != kind or source.get('url') != BOARD:
        raise ValueError('Unsupported Codelitt source')
    listing = Listing()
    listing.feed(_page(BOARD))
    # A changed or empty page cannot safely prove every previous job was removed.
    if not listing.rows or any(not row['title'].strip() for row in listing.rows):
        raise ValueError('Codelitt listing is empty or unrecognized')
    postings = []
    for row in listing.rows:
        url = BOARD + '/' + row['id']
        description = Description()
        description.feed(_page(url))
        text = _plain(''.join(description.parts))
        if not text:
            raise ValueError('Codelitt opening has no recognized description')
        apply_path = '/careers/' + row['id'] + '/apply'
        raw = {'id': row['id'], 'title': row['title'].strip(), 'url': url,
               'description': text, 'place_labels': [row['location'].strip()],
               'application_url': f'https://{_HOST}{apply_path}' if apply_path in description.links else None}
        postings.append(_normalize(source, raw))
    return postings

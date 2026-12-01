"""Conservative verification of supplied live page text; never fetch pages."""
import re
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from publicsuffixlist import PublicSuffixList

from .collector import _languages, _location

_SUFFIXES = PublicSuffixList()
_TRACKING = re.compile(r'^(?:utm_.+|gclid|fbclid|msclkid|gh_src)$', re.I)
_RESERVED = {'local', 'localhost', 'internal', 'intranet', 'invalid', 'test', 'example', 'onion'}


def public_url(value):
    """Canonicalize plausible public HTTPS DNS URLs without resolving them."""
    if not isinstance(value, str) or any(ord(c) < 33 or ord(c) == 127 for c in value):
        return None
    try:
        parts = urlsplit(value)
        host = parts.hostname
        if parts.scheme != 'https' or not host or parts.username is not None or parts.password is not None or parts.port is not None:
            return None
        host = host.encode('idna').decode('ascii').lower().rstrip('.')
        labels = host.split('.')
        if (len(labels) < 2 or labels[-1] in _RESERVED or len(labels[-1]) < 2
                or not re.fullmatch(r'[a-z][a-z0-9-]*', labels[-1])
                or any(not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label) for label in labels)):
            return None
        if all(re.fullmatch(r'(?:0x[0-9a-f]+|[0-9]+)', label) for label in labels):
            return None
        query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not _TRACKING.match(k)])
        url = urlunsplit(('https', host, parts.path or '/', query, ''))
        return url if len(url) <= 2048 else None
    except (ValueError, UnicodeError):
        return None


def page_closed(markdown):
    """Recognize explicit closure, not merely a deadline or missing content."""
    return isinstance(markdown, str) and bool(re.search(
        r"^[ \t#*]*(?:this (?:job|position|opening|role)(?: posting)? (?:is |has been |has )?"
        r"(?:no longer (?:available|open|accepting applications)|filled|closed|expired)"
        r"|(?:we are |we['’]re )?no longer accepting applications for this (?:role|position|job)"
        r"|applications (?:for this (?:job|role|position) )?are closed)"
        r"(?:[.!](?=\s|$)|[.!* \t]*$)", markdown, re.I | re.M))


def registrable_domain(url):
    return _SUFFIXES.privatesuffix(urlsplit(url).hostname) or ''


def domain_matches_employer(url, company):
    company_token = re.sub(r'[^a-z0-9]', '', company.casefold())
    host_token = registrable_domain(url).partition('.')[0].replace('-', '')
    return len(company_token) >= 3 and company_token == host_token


def verify_page(url, markdown, title):
    """Return a normalized posting only when the page supports one opening."""
    url = public_url(url)
    if not url or not isinstance(markdown, str) or not isinstance(title, str):
        return None
    if page_closed(markdown):
        return None
    headings = re.findall(r'(?m)^#{1,2}\s+(.+?)\s*$', markdown)
    candidates = [h for h in headings if h.casefold() in title.casefold()]
    if not candidates:
        return None
    role = re.sub(r'\s+', ' ', max(candidates, key=len)).strip()
    if len(role) < 4 or len(role) > 150 or re.search(r'\b(?:jobs|open roles|open positions|careers|job openings)\b', role, re.I):
        return None
    if not re.search(r"\b(?:responsibilities|what you(?:'ll| will) do|your role|what you will be doing|duties|impact you.ll have|you will|you'll|to build|to develop)\b", markdown, re.I):
        return None
    company_match = re.search(r'(?im)^\s*(?:company|employer)\s*:\s*([^\n]+)', markdown)
    company = company_match.group(1).strip() if company_match else None
    if not company and '|' in title:
        pieces = [part.strip() for part in title.split('|')]
        company = next((part for part in pieces if role.casefold() not in part.casefold()), None)
        if company:
            company = re.sub(r'^careers?\s+at\s+', '', company, flags=re.I)
    if not company:
        match = re.search(r'\bat\s+([^|]+)$', title, re.I)
        company = match.group(1).strip() if match else None
    if not company or len(company) > 100:
        return None
    if not domain_matches_employer(url, company):
        return None
    links = re.findall(r'\[([^\]]+)\]\(([^)\s]+)(?:\s+"[^"]*")?\)', markdown)
    apply = next((safe for label, target in links if re.search(r'\b(?:apply|application)\b', label, re.I)
                  and (safe := public_url(urljoin(url, target)))), None)
    if not apply and not re.search(r'\b(?:apply (?:now|if|for|to|directly)|application form|question of the form|submit (?:your |an )?application)\b', markdown, re.I):
        return None
    location = re.search(r'(?im)^[ \t]*(?:location|workplace)[ \t]*(?::[ \t]*|\n[ \t]*\n?)([^\n]+)', markdown)
    label = location.group(1).strip() if location else None
    if label and re.search(r'(?im)^location type\s*\n\s*remote\s*$', markdown):
        label += ' | Remote'
    if not label and (match := re.search(r'\(([^()]*(?:remote|hybrid|on.?site)[^()]*)\)', title, re.I)):
        label = match.group(1).strip()
    raw = {'title': role, 'url': url, 'application_url': apply, 'description': markdown,
           'place_labels': [label] if label else []}
    labels, scope, evidence = _location('web', raw)
    return {'key': 'web:' + url, 'title': role, 'company': company, 'url': url,
            'application_url': apply, 'location': ' | '.join(labels) or 'Not disclosed',
            'location_evidence': evidence, 'description': markdown, 'salary': 'Not disclosed',
            'salary_usd_max': None, 'location_scope': scope,
            'required_languages': _languages(markdown), 'raw': raw}

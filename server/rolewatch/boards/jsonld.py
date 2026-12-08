"""Sites outside any supported ATS whose sitemaps list pages with schema.org JobPosting markup.

A source is one job sitemap on a site: a sitemap, or sitemap index, whose pages are mostly postings."""
import re
import zlib
from collections import Counter
from datetime import UTC, datetime, timedelta
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser
from xml.etree import ElementTree

from .. import source_http
from .career import page_job_postings, schema_posting, structured_salary
from .common import Adapter, url_parts

_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]")
_SITEMAP = re.compile(r"(?:/[A-Za-z0-9._~-]+)*/([A-Za-z0-9][A-Za-z0-9._-]{0,99})")
ROBOTS_AGENT = "rolewatch"
# Sitemap files one read follows, counting nested sitemap indexes.
MAX_SITEMAP_FILES = 50
MAX_SITEMAP_BYTES = 50_000_000  # The sitemap protocol's own limit, uncompressed.
# Pages a read fetches that the index does not hold yet. Newest first, so a large site catches up over crawls.
NEW_PAGES_PER_READ = 200
# Pages a validation samples from each sitemap. A job sitemap is one where most of them are postings.
SAMPLE_PAGES = 3


class SiteBlocked(ValueError):
    """The site's robots.txt or access rules keep the crawler out."""


def _robots(host):
    robots = RobotFileParser()
    try:
        body = source_http.fetch(f"https://{host}/robots.txt", "text/plain")
    except HTTPError as error:
        error.close()
        if error.code in (401, 403):
            raise SiteBlocked(f"{host} refuses robots.txt") from error
        if 400 <= error.code < 500:
            robots.allow_all = True
            return robots
        raise
    robots.parse(body.decode("utf-8", errors="replace").splitlines())
    return robots


def _allowed(robots, url):
    return robots.can_fetch(ROBOTS_AGENT, url)


def _sitemap_xml(url, *, redirected=False):
    """A sitemap's final URL and parsed XML. Follows one redirect on the same host, as WordPress's /sitemap.xml."""
    try:
        body = source_http.fetch(url, "application/xml")
    except HTTPError as error:
        if error.code in (401, 403):
            error.close()
            raise SiteBlocked(f"{url} refuses the crawler") from error
        target = url_parts(urljoin(url, (error.headers or {}).get("Location") or ""))
        if 300 <= error.code < 400 and not redirected and target and target.hostname == urlsplit(url).hostname:
            error.close()
            return _sitemap_xml(target._replace(fragment="").geturl(), redirected=True)
        raise
    if body[:2] == b"\x1f\x8b":
        inflate = zlib.decompressobj(wbits=31)
        body = inflate.decompress(body, MAX_SITEMAP_BYTES)
        if inflate.unconsumed_tail:
            raise ValueError("Sitemap exceeds the size limit")
    try:
        return url, ElementTree.fromstring(body)
    except ElementTree.ParseError as error:
        raise ValueError(f"Invalid sitemap {url}") from error


def _tag(element):
    return element.tag.rsplit("}", 1)[-1]


def _children(element, name):
    return [child for child in element if _tag(child) == name]


def _text(element, name):
    found = next(iter(_children(element, name)), None)
    return (found.text or "").strip() if found is not None else ""


def sitemap_pages(url, robots):
    """Each sitemap file under url, with the pages it lists newest first. Follows indexes on the same host."""
    host = urlsplit(url).hostname
    queue, seen, files = [url], set(), []
    while queue:
        sitemap = queue.pop(0)
        if sitemap in seen:
            continue
        if len(seen) == MAX_SITEMAP_FILES:
            raise ValueError(f"{url} lists more than {MAX_SITEMAP_FILES} sitemaps")
        seen.add(sitemap)
        sitemap, root = _sitemap_xml(sitemap)
        entries = {}
        for item in _children(root, "sitemap") + _children(root, "url"):
            loc = _text(item, "loc")
            parts = url_parts(loc)
            if parts and parts.hostname == host and _allowed(robots, loc):
                entries[parts._replace(fragment="").geturl()] = _text(item, "lastmod")
        if _tag(root) == "sitemapindex":
            queue += entries
        elif _tag(root) == "urlset":
            files.append((sitemap, sorted(entries, key=entries.get, reverse=True)))
        else:
            raise ValueError(f"Invalid sitemap {sitemap}")
    return files


def requisition(url):
    """A page's path and query, which identify its posting on the site."""
    parts = urlsplit(url)
    return (parts.path + (f"?{parts.query}" if parts.query else "")).lower()


def organization(job):
    employer = job.get("hiringOrganization")
    name = employer.get("name") if isinstance(employer, dict) else employer
    return " ".join(name.split()) if isinstance(name, str) else ""


def expired(job, now=None):
    """Whether validThrough has passed. A date alone is valid through the end of that day."""
    value = job.get("validThrough")
    try:
        end = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return False
    if len(value) == 10:
        end += timedelta(days=1)
    return end.replace(tzinfo=end.tzinfo or UTC) <= (now or datetime.now(UTC))


def _complete(job):
    """Google's required JobPosting fields. A remote posting may name no jobLocation."""
    return bool(job.get("title") and job.get("description") and job.get("datePosted") and organization(job)
                and (job.get("jobLocation") or job.get("jobLocationType") == "TELECOMMUTE"))


def read_page(_source, url):
    """The posting a page publishes, or None for a page that is gone, expired, or not one complete posting."""
    try:
        jobs = page_job_postings(url)
    except HTTPError as error:
        if 300 <= error.code < 400:  # A moved page is not the listed posting. The sitemap lists the new URL.
            error.close()
            return None
        raise
    if len(jobs or ()) != 1 or not _complete(jobs[0]) or expired(jobs[0]):
        return None
    return schema_posting(jobs[0], requisition(url), url)


def _listed_pages(source, _exact, *, exact_only):
    robots = _robots(urlsplit(source["url"]).hostname)
    if not _allowed(robots, source["url"]):
        raise SiteBlocked(f"robots.txt disallows {source['url']}")
    return [page for _, pages in sitemap_pages(source["url"], robots) for page in pages]


def aggregator(jobs):
    """Whether most postings name an employer other than the site's owner, the employer named most."""
    names = Counter(organization(job).casefold() for job in jobs)
    return bool(names) and names.most_common(1)[0][1] * 2 < len(jobs)


def _registrable(url):
    parts = urlsplit(url)
    return not parts.query and _SITEMAP.fullmatch(parts.path)


def discover(domain):
    """Find a domain's job sitemaps by sampling the newest pages of each. Returns the sources to register."""
    for host in dict.fromkeys((domain, "www." + domain.removeprefix("www."))):
        try:
            robots = _robots(host)
        except HTTPError as error:
            if 300 <= error.code < 400:
                continue  # The site lives on its www host, or elsewhere.
            raise
        roots = [url for url in robots.site_maps() or [f"https://{host}/sitemap.xml"]
                 if (parts := url_parts(url)) and parts.hostname == host and _allowed(robots, url)]
        found, jobs = [], []
        try:
            for root in dict.fromkeys(roots):
                for sitemap, pages in sitemap_pages(root, robots):
                    sample = [row for page in pages[:SAMPLE_PAGES] if (row := read_page(None, page))]
                    if pages and len(sample) * 2 > len(pages[:SAMPLE_PAGES]) and _registrable(sitemap):
                        found.append(sitemap)
                        jobs += [row["jobPosting"] for row in sample]
        except HTTPError as error:
            if error.code in (401, 403):
                raise SiteBlocked(f"{host} refuses the crawler") from error
            if 300 <= error.code < 400:
                continue  # The sitemap lives on the www host, or elsewhere.
            raise
        if not found:
            raise ValueError(f"{host} lists no JobPosting pages in its sitemaps")
        is_aggregator = aggregator(jobs)
        name = host if is_aggregator else Counter(organization(job) for job in jobs).most_common(1)[0][0]
        return [{"kind": "jsonld", "url": url, "name": name, "aggregator": is_aggregator} for url in dict.fromkeys(found)]
    raise ValueError(f"{domain} redirects off its own host")


ADAPTER = Adapter(
    (_HOST, _SITEMAP, ""),
    detail_targets=_listed_pages, fetch_detail=read_page, target_requisition=lambda _source, url: requisition(url),
    salary=lambda raw: structured_salary(raw.get("baseSalary")), new_detail_limit=NEW_PAGES_PER_READ,
    expired=lambda raw: isinstance(raw.get("jobPosting"), dict) and expired(raw["jobPosting"]),
)

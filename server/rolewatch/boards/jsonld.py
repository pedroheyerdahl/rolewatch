"""Sites outside any supported ATS whose sitemaps list pages with schema.org JobPosting markup.

A source is one job sitemap on a site: a sitemap file whose pages are mostly postings."""
import io
import re
import zlib
from collections import Counter
from datetime import UTC, date, datetime
from itertools import zip_longest
from threading import BoundedSemaphore
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree

from .. import source_http
from .career import PageWithoutPosting, employer_name, page_job_postings, schema_posting
from .common import Adapter, url_parts

_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]")
_SITEMAP = re.compile(r"(?:/[A-Za-z0-9._~-]+)*/([A-Za-z0-9][A-Za-z0-9._-]{0,99})")
# Sitemap files one read or one site's discovery follows, counting nested sitemap indexes.
MAX_SITEMAP_FILES = 50
# The sitemap protocol's own limits: 50 MB uncompressed and 50,000 URLs.
MAX_SITEMAP_BYTES = 50_000_000
MAX_SITEMAP_ENTRIES = 50_000
# Pages a read fetches that the index does not hold yet, newest first. A first read of a large site takes
# several crawls, so one crawl of thousands of new sites still fits between slots.
NEW_PAGES_PER_READ = 50
# Pages a validation samples from each sitemap. A job sitemap is one where most of them are postings.
SAMPLE_PAGES = 3
# Postings a validation reads to tell an employer's own site from an aggregator.
EMPLOYER_SAMPLE = 10
# Hundreds of reads start together, and memory the process grows to is rarely given back. Parsing runs on one core
# whatever the threads, so parsing two at a time takes no longer and holds two sitemaps' trees instead of hundreds.
_parsing = BoundedSemaphore(2)


class SiteBlocked(ValueError):
    """The site's robots.txt or access rules keep the crawler out."""


class TooManySitemaps(ValueError):
    pass


def _fetch(url, accept):
    """The final URL and body. Follows one redirect on the same host and raises the HTTPError for one off it."""
    try:
        return url, source_http.fetch(url, accept)
    except HTTPError as error:
        location = (error.headers or {}).get("Location") or ""
        target = url_parts(urljoin(url, location)) if 300 <= error.code < 400 else None
        if not target or target.hostname != urlsplit(url).hostname:
            raise
        error.close()
        url = target._replace(fragment="").geturl()
        return url, source_http.fetch(url, accept)


def _robots(host):
    """The site's robots.txt rules, read as RFC 9309 specifies. A missing robots.txt allows everything."""
    def status(url):
        try:
            return 200, _fetch(url, "text/plain")[1]
        except HTTPError as error:
            error.close()
            return error.code, b""
    try:
        return source_http.read_robots(host, status)
    except source_http.RobotsRefused as error:
        raise SiteBlocked(str(error)) from error


def _tag(element):
    return element.tag.rsplit("}", 1)[-1]


def _text(element, name):
    found = next((child for child in element if _tag(child) == name), None)
    return (found.text or "").strip() if found is not None else ""


def _sitemap(url):
    """A sitemap's final URL, its root tag, and the lastmod of each location it lists, parsed as a stream."""
    try:
        url, body = _fetch(url, "application/xml")
    except HTTPError as error:
        if error.code in (401, 403):
            error.close()
            raise SiteBlocked(f"{url} refuses the crawler") from error
        raise
    with _parsing:
        return url, *_parse_sitemap(url, body)


def _parse_sitemap(url, body):
    if body[:2] == b"\x1f\x8b":
        inflate = zlib.decompressobj(wbits=31)
        try:
            body = inflate.decompress(body, MAX_SITEMAP_BYTES)
        except zlib.error as error:
            raise ValueError(f"Invalid gzip sitemap {url}") from error
        if inflate.unconsumed_tail:
            raise ValueError("Sitemap exceeds the size limit")
    root, entries = None, {}
    try:
        for event, element in ElementTree.iterparse(io.BytesIO(body), events=("start", "end")):
            if root is None:
                root = element
            elif event == "end" and _tag(element) in ("url", "sitemap"):
                entries[_text(element, "loc")] = _text(element, "lastmod")
                if len(entries) > MAX_SITEMAP_ENTRIES:
                    raise ValueError(f"Sitemap {url} lists more than {MAX_SITEMAP_ENTRIES} URLs")
                root.clear()  # Keep memory flat.
    except ElementTree.ParseError as error:
        raise ValueError(f"Invalid sitemap {url}") from error
    if root is None or _tag(root) not in ("urlset", "sitemapindex"):
        raise ValueError(f"Invalid sitemap {url}")
    return _tag(root), entries


def sitemap_pages(url, robots, *, seen=None, failures=None):
    """Yield each sitemap file under url with the pages it lists newest first. Follows indexes on the same host.

    seen counts the sitemap files read across calls. With a failures list, a sitemap that cannot be read is collected
    there and passed over, as discovery does; a crawl read fails instead, so it closes nothing."""
    host = urlsplit(url).hostname
    queue, seen = [url], set() if seen is None else seen
    while queue:
        sitemap = queue.pop(0)
        if sitemap in seen:
            continue
        if len(seen) >= MAX_SITEMAP_FILES:
            raise TooManySitemaps(f"{url} lists more than {MAX_SITEMAP_FILES} sitemaps")
        seen.add(sitemap)
        try:
            sitemap, kind, entries = _sitemap(sitemap)
        except (OSError, ValueError) as error:
            if isinstance(error, HTTPError):
                error.close()
            if failures is not None:
                failures.append(error)
                continue
            if (sitemap != url and isinstance(error, HTTPError) and 300 <= error.code < 400):
                continue  # A listed sitemap that moved off the host is never read.
            raise
        listed = {}
        for loc, lastmod in entries.items():
            parts = url_parts(loc)
            if parts and parts.hostname == host and robots.can_fetch(loc, source_http.ROBOTS_AGENT):
                listed[parts._replace(fragment="").geturl()] = lastmod
        if kind == "sitemapindex":
            queue += listed
        else:
            yield sitemap, sorted(listed, key=listed.get, reverse=True)


def requisition(url):
    """A page's path and query, which identify its posting on the site."""
    parts = urlsplit(url)
    return (parts.path + (f"?{parts.query}" if parts.query else "")).lower()


def organization(job):
    return employer_name(job.get("hiringOrganization"))


def expired(job, now=None):
    """Whether validThrough has passed. A date alone is valid through the end of that day."""
    value, now = job.get("validThrough"), now or datetime.now(UTC)
    try:
        return date.fromisoformat(value) < now.date()
    except (TypeError, ValueError):
        pass  # It names a time, or nothing valid.
    try:
        end = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return False
    return end.replace(tzinfo=end.tzinfo or UTC) <= now


def _complete(job):
    """Google's required JobPosting fields. A remote posting may name no jobLocation."""
    return bool(job.get("title") and job.get("description") and job.get("datePosted") and organization(job)
                and (job.get("jobLocation") or job.get("jobLocationType") == "TELECOMMUTE"))


def read_page(_source, url):
    """The posting a page publishes, or None for a page that is gone, redirects, or is expired.

    A page that answers without one complete posting raises PageWithoutPosting: a site that drops its markup or
    serves a bot check must not close the postings it holds."""
    try:
        jobs = page_job_postings(url)
    except HTTPError as error:
        if 300 <= error.code < 400:  # A listed page that redirects, as a filled vacancy does, is not its posting.
            error.close()
            return None
        raise
    if jobs is None:
        return None
    if len(jobs) != 1 or not _complete(jobs[0]):
        raise PageWithoutPosting(f"{url} publishes no one complete JobPosting")
    if expired(jobs[0]):
        return None
    return schema_posting(jobs[0], requisition(url), url)


def _listed_pages(source, _exact, *, exact_only):
    robots = _robots(urlsplit(source["url"]).hostname)
    if not robots.can_fetch(source["url"], source_http.ROBOTS_AGENT):
        raise SiteBlocked(f"robots.txt disallows {source['url']}")
    return [page for _, pages in sitemap_pages(source["url"], robots) for page in pages]


def aggregator(jobs):
    """Whether most postings name an employer other than the site's owner, the employer named most."""
    names = Counter(organization(job).casefold() for job in jobs)
    return bool(names) and names.most_common(1)[0][1] * 2 < len(jobs)


def _registrable(url):
    parts = urlsplit(url)
    return not parts.query and _SITEMAP.fullmatch(parts.path)


def _sitemap_roots(robots, host):
    """The sitemaps robots.txt lists on this host, upgraded to HTTPS, or the conventional one when it lists none."""
    listed = []
    for url in robots.sitemaps:
        parts = url_parts("https://" + url.removeprefix("http://") if url.startswith("http://") else url)
        if parts and parts.hostname == host:
            listed.append(parts._replace(fragment="").geturl())
    return [url for url in dict.fromkeys(listed or [f"https://{host}/sitemap.xml"]) if robots.can_fetch(url, source_http.ROBOTS_AGENT)]


def _sample(pages, read):
    """Each page's posting, or None. A page read once is not fetched again, and one that fails is no posting."""
    for page in pages:
        if page not in read:
            try:
                read[page] = read_page(None, page)
            except (OSError, ValueError):
                read[page] = None
    return [read[page] for page in pages]


def _discover_host(host, robots, reposts):
    """The host's job sitemaps. A sitemap or sample page that fails is passed over, so one broken file elsewhere on
    the site does not hide the job sitemaps."""
    if robots is None:
        robots = _robots(host)
    found, seen, read, failures = {}, set(), {}, []
    try:
        for root in _sitemap_roots(robots, host):
            for sitemap, pages in sitemap_pages(root, robots, seen=seen, failures=failures):
                if not pages or not _registrable(sitemap):  # A sitemap that cannot be registered needs no sample.
                    continue
                sample = _sample(pages[:SAMPLE_PAGES], read)
                if sum(row is not None for row in sample) * 2 > len(sample):
                    found.setdefault(sitemap, pages)
    except TooManySitemaps:
        pass  # Keep the job sitemaps found before the limit.
    if not found:
        # A sitemap that did not answer may still hold the postings, so the harvest tries again before rejecting.
        transient = [error for error in failures if source_http.transient(error)]
        raise transient[0] if transient else ValueError(f"{host} lists no JobPosting pages in its sitemaps")
    # Read a few more postings so a staffing site's newest ads for one client do not make it that client's site.
    pages = [page for listed in zip_longest(*found.values()) for page in listed if page]
    jobs = [row["jobPosting"] for row in _sample(pages[:EMPLOYER_SAMPLE], read) if row]
    if not jobs:
        raise ValueError(f"{host} answered no JobPosting in its employer sample")
    is_aggregator = reposts(host, jobs)
    name = host if is_aggregator else Counter(organization(job) for job in jobs).most_common(1)[0][0]
    return [{"kind": "jsonld", "url": url, "name": name, "aggregator": is_aggregator} for url in found]


def discover(domain, *, job_leads=(), reposts=lambda _host, jobs: aggregator(jobs)):
    """Find a domain's job sitemaps by sampling the newest pages of each. Returns the sources to register.

    `reposts` decides from a host and its sampled postings whether the site is an aggregator.

    A site may serve its sitemaps only on the www host, because the bare domain has nothing to read, does not
    resolve, or has no certificate. A network or server error on both hosts is transient, so the harvest tries again."""
    lead_robots = {}
    lead_failure = None
    for lead in job_leads:
        lead_host = urlsplit(lead).hostname
        if lead_host not in lead_robots:
            lead_robots[lead_host] = _robots(lead_host)
        if not lead_robots[lead_host].can_fetch(lead, source_http.ROBOTS_AGENT):
            continue
        try:
            if read_page(None, lead) is not None:
                break
        except (OSError, ValueError) as error:
            if isinstance(error, HTTPError):
                error.close()
            if source_http.transient(error) and not isinstance(error, source_http.NonPublicAddress):
                lead_failure = error
    else:
        if lead_failure is not None:
            raise lead_failure
        if job_leads:
            raise PageWithoutPosting(f"{domain} does not link to a readable open posting")

    errors = []
    for host in dict.fromkeys((domain, "www." + domain.removeprefix("www."))):
        try:
            return _discover_host(host, lead_robots.get(host), reposts)
        except (OSError, ValueError) as exc:
            if isinstance(exc, SiteBlocked) and not errors:
                raise  # The main host refuses the crawler, so the site is blocked.
            errors.append(exc)
    # Which failure the harvest sees decides whether it tries the site again: a robots.txt that could not answer is
    # temporary, so it outranks every answer the other host gave, a refusal included.
    for kind in (source_http.RobotsUnavailable, SiteBlocked):
        if found := next((exc for exc in errors if isinstance(exc, kind)), None):
            raise found
    answered = [exc for exc in errors if isinstance(exc, ValueError)
                or (isinstance(exc, HTTPError) and 300 <= exc.code < 500)]
    raise (answered or errors)[0]


ADAPTER = Adapter(
    (_HOST, _SITEMAP),
    detail_targets=_listed_pages, fetch_detail=read_page, target_requisition=lambda _source, url: requisition(url),
    new_detail_limit=NEW_PAGES_PER_READ,
    expired=lambda raw: isinstance(raw.get("jobPosting"), dict) and expired(raw["jobPosting"]),
    stored_fields={"jobPosting": {"validThrough": None}},
)

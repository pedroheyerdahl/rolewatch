"""Arbetsförmedlingen's JobStream: every ad on Platsbanken, Sweden's public job board.

Terms: https://jobstream.api.jobtechdev.se licenses the ads under CC0, so they can be stored and shown with no
attribution. The API takes no key and names no rate limit. Contact: opendata@arbetsformedlingen.se.

The snapshot lists every published ad. The stream returns each ad changed inside a time window, and a stub for each
ad removed in it. Its times are Swedish local time.
"""
import json
import re
from codecs import getincrementaldecoder
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from .. import source_http
from ..telemetry import event
from .common import Adapter, format_description, plain

FEED = "https://jobstream.api.jobtechdev.se/v2/stream"
SNAPSHOT = "https://jobstream.api.jobtechdev.se/v2/snapshot"
# A busy hour of changes is a few megabytes, so each window stays well inside the response limit.
WINDOW = timedelta(hours=1)
# Reread the end of the last window, so a change the stream records late is not skipped.
OVERLAP = timedelta(minutes=10)
# A window too large or slow to read is halved down to this, so one busy hour cannot stall the feed.
MIN_WINDOW = timedelta(minutes=5)
SNAPSHOT_BATCH = 500
SNAPSHOT_TIMEOUT = 300
_ZONE = ZoneInfo("Europe/Stockholm")
_GAP = re.compile(r"[\s,]*")
# No ad comes near this size, so a snapshot that buffers more without completing an item is malformed.
MAX_PENDING_CHARS = 16_000_000


def _local(moment):
    # shortcut: the API takes local time without an offset, so the repeated hour when summer time ends is read once.
    return moment.astimezone(_ZONE).strftime("%Y-%m-%dT%H:%M:%S")


def _published(value):
    try:
        return datetime.fromisoformat(value).replace(tzinfo=_ZONE).isoformat()
    except (TypeError, ValueError):
        return None


def _ads(rows):
    """Map each valid ad. One malformed ad is skipped and counted, so it cannot stall the feed."""
    ads = [_ad(row) for row in rows if isinstance(row, dict) and str(row.get("id") or "").isdecimal()
           and isinstance(row.get("headline"), str) and row["headline"].strip()]
    if skipped := len(rows) - len(ads):
        event("feed_rows_skipped", level="warn", kind="jobtech", seen=skipped)
    return ads


def _ad(row):
    identifier = row["id"]
    employer = row.get("employer") if isinstance(row.get("employer"), dict) else {}
    application = row.get("application_details") if isinstance(row.get("application_details"), dict) else {}
    description = row.get("description") if isinstance(row.get("description"), dict) else {}
    return {
        **row,
        # The formatted copy repeats the text as HTML.
        "description": {key: value for key, value in description.items() if key != "text_formatted"},
        "title": row.get("headline"), "application_url": application.get("url"),
        # Platsbanken's page for the ad, which is also its webpage_url.
        "url": f"https://arbetsformedlingen.se/platsbanken/annonser/{identifier}",
        "company": {"name": employer.get("name") or employer.get("workplace")},
        "first_published": _published(row.get("publication_date")),
    }


def array_items(response):
    """Yield each item of a JSON array body as it arrives, so the snapshot never sits in memory whole."""
    decoder, utf8 = json.JSONDecoder(), getincrementaldecoder("utf-8")()
    buffer, opened = "", False
    while True:
        chunk = response.read(1 << 20)
        buffer += utf8.decode(chunk, final=not chunk)
        if not opened:
            buffer = buffer.lstrip()
            if buffer and buffer[0] != "[":
                raise ValueError("Invalid JobStream snapshot")
            opened, buffer = bool(buffer), buffer[1:] if buffer else buffer
        position = 0
        while opened:
            position = _GAP.match(buffer, position).end()
            if buffer.startswith("]", position):
                return
            try:
                item, position = decoder.raw_decode(buffer, position)
            except json.JSONDecodeError:
                break  # The item continues in the next chunk.
            yield item
        buffer = buffer[position:]
        if len(buffer) > MAX_PENDING_CHARS:
            raise ValueError("Invalid JobStream snapshot item")
        if not chunk:
            raise ValueError("JobStream snapshot ended before its listing closed")


def _snapshot():
    started = datetime.now(timezone.utc)
    request = source_http.build_request(SNAPSHOT, "application/json")
    batch = []
    with source_http.open_response(request, SNAPSHOT_TIMEOUT) as response:
        for row in array_items(response):
            batch.append(row)
            if len(batch) == SNAPSHOT_BATCH:
                yield _ads(batch), None, None
                batch = []
    # The snapshot lists every ad from the moment it was requested, so the stream resumes there.
    yield _ads(batch), None, started


def read_changes(source, since):
    """Read the whole snapshot when the source has never been read, and the stream since the last read after that.

    A snapshot batch has no removals (None): the batch that reads through a time ends a whole listing."""
    if since is None:
        yield from _snapshot()
        return
    now = datetime.now(timezone.utc)
    start, window = since - OVERLAP, WINDOW
    while start < now:
        end = min(start + window, now)
        query = urlencode({"updated-after": _local(start), "updated-before": _local(end)})
        try:
            rows = source_http.fetch_json(f"{source['url']}?{query}", timeout=60)
        except (source_http.ResponseTooLarge, TimeoutError):
            if end - start <= MIN_WINDOW:
                raise
            window = (end - start) / 2
            continue
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError("Invalid JobStream window")
        removed = [str(row.get("id")) for row in rows if row.get("removed") is True]
        yield _ads([row for row in rows if row.get("removed") is not True]), removed, end
        start, window = end, WINDOW


def places(raw):
    address = raw.get("workplace_address") if isinstance(raw.get("workplace_address"), dict) else {}
    town = address.get("city") or address.get("municipality")
    return [", ".join(part for part in (town, address.get("region"), address.get("country"))
                      if isinstance(part, str) and part)]


def _label(raw, field):
    value = raw.get(field)
    return value.get("label") if isinstance(value, dict) else None


def employment(raw):
    return [(field, label) for field in ("employment_type", "working_hours_type", "duration")
            if (label := _label(raw, field))]


def description(raw):
    text = raw.get("description") if isinstance(raw.get("description"), dict) else {}
    return format_description([("Role", text.get("text")), ("Company", text.get("company_information")),
                               ("Needs", text.get("needs")), ("Requirements", text.get("requirements")),
                               ("Conditions", text.get("conditions"))])


ADAPTER = Adapter(
    (("jobstream.api.jobtechdev.se",), re.compile(r"/v2/(stream)"), ""),
    feed=(FEED, "Arbetsförmedlingen"), read_changes=read_changes, places=places, description=description,
    salary=lambda raw: (plain(raw.get("salary_description")) or "Not disclosed", None),
)

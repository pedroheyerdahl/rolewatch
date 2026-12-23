"""Collect and normalize postings from supported public boards."""
import dataclasses
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextvars import copy_context
from datetime import UTC, datetime
from itertools import islice
from threading import Lock
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import urlunsplit

from . import source_http
from .boards import (ADAPTERS, ENTERPRISE_KINDS, UNDISCLOSED_EMPLOYER, career, posting_key, stored_inputs,
                     posting_location, validate_source, workday)
from .boards.common import MovingListing, exact_routes, https_parts, plain

# Pages whose last read failed in passing get at most this fraction (1/n) of a read's new-page budget.
RETRY_SHARE = 5
# A read whose detail pages all failed, at least this many, failed as a whole.
FAILED_PAGES_FLOOR = 5
DETAIL_WORKERS = 3


class PartialBoardRead(Exception):
    def __init__(self, postings, error, *, closed_keys=()):
        self.postings = postings
        self.closed_keys = frozenset(closed_keys)
        super().__init__(f"{type(error).__name__}: {error}")
        self.__cause__ = error


@dataclasses.dataclass
class BoardRead:
    """One source's read, including evidence carried across a throttle retry."""
    source: dict
    postings: list[dict] = dataclasses.field(default_factory=list)
    failure: Exception | None = None
    started: datetime | None = None
    duration_ms: int | None = None
    gone: set[str] = dataclasses.field(default_factory=set)
    without_posting: set[str] = dataclasses.field(default_factory=set)
    retry: set[str] = dataclasses.field(default_factory=set)
    unread_details: bool = False
    # None means the listing supplied the postings. An empty dict means every detail was reused.
    fetched: dict[str, dict] | None = None

    @property
    def stopped(self):
        return isinstance(self.failure, source_http.ReadStopped)

    @property
    def complete(self):
        return self.failure is None


def _read_board(collect_board, read, options):
    if read.started is None:
        read.started = datetime.now(UTC)
    return collect_board(read.source, read=read, **options)


def _board_result(read, future):
    failure = future.exception()
    partial = isinstance(failure, PartialBoardRead)
    postings = failure.postings if partial else [] if failure else future.result()
    closed = set(failure.closed_keys) if partial and read.source["kind"] == "workday" else set()
    if read.postings:
        if isinstance(failure, (OSError, ValueError, PartialBoardRead)):
            # Only the retry can confirm closures. It may see alternate pages the first attempt missed.
            closed.difference_update(posting["key"] for posting in postings)
            postings = list({posting["key"]: posting for posting in (*read.postings, *postings)
                             if posting["key"] not in closed}.values())
        if read.fetched:
            # A retry can reuse a listing whose detail was fetched in the first attempt.
            fetched = read.fetched
            read.fetched = {}
            for i, posting in enumerate(postings):
                key = posting["key"]
                if key in fetched:
                    postings[i] = read.fetched[key] = fetched[key]
    read.postings = postings
    read.failure = failure.__cause__ if partial else failure
    return closed


def _finish_read(read, closed, started):
    if not read.complete:
        read.gone = closed
    read.duration_ms = round((monotonic() - started) * 1000)
    return read


def _throttled(source, cause):
    return isinstance(cause, workday.WorkdayRateLimited) or (
        source["kind"] in ENTERPRISE_KINDS and isinstance(cause, HTTPError) and cause.code in (429, 503))


def collect_boards(checks, collect_board, *, check_cancelled, concurrency=4, workday_wait=workday.INLINE_WAIT):
    """Read boards in order with up to concurrency in flight, then give throttled enterprise boards a second pass.

    A Workday request waits up to workday_wait seconds for its egress lane, or as long as the lane rests when None."""
    deferred, pending, fetching = [], iter(checks), {}
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        while True:
            starting = list(islice(pending, concurrency - len(fetching)))
            if starting:
                check_cancelled()
            for source, options in starting:
                if source["kind"] == "workday":
                    call_context = workday.request_context(check_cancelled, max_wait=workday_wait)
                else:
                    call_context = copy_context()
                read = BoardRead(source)
                future = pool.submit(call_context.run, _read_board, collect_board, read, options)
                fetching[future] = read, options, monotonic()
            if not fetching:
                break
            # A slow board holds only its own slot, so the next board starts as soon as any read ends.
            for future in wait(fetching, return_when=FIRST_COMPLETED).done:
                read, options, started = fetching.pop(future)
                closed = _board_result(read, future)
                if _throttled(read.source, read.failure):
                    deferred.append((getattr(read.failure, "attempted", True), read, options, started))
                else:
                    yield _finish_read(read, closed, started)

        # The whole pass shares one wait, so retrying many boards, or one board's many requests, stays bounded.
        retry = workday.request_context(check_cancelled, max_wait=None, wait_in_all=workday.RETRY_WAIT)
        # Check boards that found their lane resting before retrying the boards that drew the 429.
        for _, read, options, started in sorted(deferred, key=lambda item: item[0]):
            check_cancelled()
            future = pool.submit(retry.run, _read_board, collect_board, read, options)
            yield _finish_read(read, _board_result(read, future), started)


@dataclasses.dataclass
class DetailHistory:
    """The index's saved postings and refresh rule. Pages without postings are oldest first, flagged for retry."""
    postings: dict
    refresh: Callable[[str], bool]
    pages: dict[str, bool] = dataclasses.field(default_factory=dict)


def collect(source: dict, *, exact_urls=(), history: DetailHistory | None = None, read: BoardRead | None = None) -> list[dict]:
    """Read a whole board, or read detail pages when requested or required by the adapter.

    Detail reads reuse saved postings until refresh selects them. If supplied, read records gone, empty,
    retry and deferred pages even when the read raises. PartialBoardRead carries verified or reused postings
    and any requisitions confirmed closed by their own pages."""
    kind = source.get("kind")
    source = {**source, "url": validate_source(kind, source.get("url"))}
    adapter = ADAPTERS[kind]
    if adapter.read_board and not (exact_urls and adapter.fetch_detail):
        rows = adapter.read_board(source)
        # Detail boards and feeds name each row's employer.
        if adapter.fetch_detail or adapter.feed:
            return normalize_board_rows(source, rows)
        return [_normalize(source, row) for row in rows]
    if not adapter.fetch_detail:
        raise ValueError(f"{kind} boards are read through their change feed")

    routes = exact_routes(source, adapter, exact_urls, strict=True)
    exact = tuple(routes) if kind == "workday" else dict(routes)
    return _read_detail_pages(source, adapter, exact, bool(exact_urls), history, read if read is not None else BoardRead(source))


def _list_detail_pages(source, adapter, exact, exact_only, history):
    """The pages to read a board's details from, and the error of a listing that moved while it was read.

    Called by the read itself, so no caller holds the listing while the read waits on its pages."""
    options = {}
    if source["kind"] == "workday" and not exact_only:
        saved = (posting["url"] for posting in history.postings.values()) if history else ()
        options["saved"] = tuple(exact_routes(source, adapter, saved, strict=False))
    try:
        return (adapter.detail_targets(source, exact, exact_only=exact_only, **options)
                if adapter.detail_targets else sorted(exact.values())), None
    except MovingListing as moving:
        if moving.targets is None:
            raise
        # The pages a moving listing named are read, but the read is partial, so it closes nothing it missed.
        return moving.targets, moving


def _pages_to_read(source, adapter, targets, history, read, forced):
    """Select details to fetch and retain listed postings that can be reused."""
    if history is None and adapter.new_detail_limit is None:
        return targets, {}, {}
    unread, untried = [], 0
    limit = adapter.new_detail_limit
    # Deduplicate targets, since distinct Workday pages can share a requisition.
    keys = {target: posting_key(source["kind"], source["url"], str(adapter.target_requisition(source, target)).lower())
            for target in dict.fromkeys(targets)}
    pages = history.pages if history else {}
    retrying = set()
    if limit is not None and pages:
        # Reserve part of the budget for the oldest listed retries.
        listed = set(keys.values())
        retries = (key for key, retry in pages.items() if retry and key in listed)
        retrying.update(islice(retries, max(1, limit // RETRY_SHARE)))
    reused = {}
    for target, key in keys.items():
        if target in forced:
            unread.append(target)
            continue
        retry = pages.get(key, False)
        if history and (key in history.postings or key in pages) and not retry:
            if not history.refresh(key):
                if key in history.postings:
                    reused[key] = history.postings[key]
                continue
        elif limit is not None:
            no_room = key not in retrying if retry else untried == limit - len(retrying)
            if no_room:
                read.unread_details = True
                continue
            untried += not retry
        unread.append(target)
    return unread, keys, reused


def _fetch_details(source, fetch, selected):
    """Let three workers pull pages independently, then return their results in listing order."""
    unread = iter(selected)
    lock = Lock()
    stopped = False
    results = []
    context = copy_context()

    def read_pages(_):
        nonlocal stopped
        while True:
            with lock:
                if stopped or (target := next(unread, None)) is None:
                    return
                index = len(results)
                results.append(None)
            try:
                result = context.copy().run(fetch, source, target)
            except (OSError, ValueError) as failure:
                result = failure
            except BaseException:
                with lock:
                    stopped = True
                raise
            with lock:
                results[index] = result
                if isinstance(result, source_http.ReadStopped):
                    stopped = True

    with ThreadPoolExecutor(max_workers=DETAIL_WORKERS) as pool:
        for _ in pool.map(read_pages, range(min(DETAIL_WORKERS, len(selected)))):
            pass
    return zip(selected, results)


def _read_detail_pages(source, adapter, exact, exact_only, history, read):  # noqa: C901
    kind = source["kind"]
    targets, listing_error = _list_detail_pages(source, adapter, exact, exact_only, history)
    forced = {workday._detail_path(path) for _, path in exact} if kind == "workday" else set()
    selected, keys, reused = _pages_to_read(source, adapter, targets, history, read, forced)
    known = history.postings if history else {}
    rows, error = [], listing_error
    missing_schema, failed_pages = {}, []
    # A failed page can stand in for its saved posting only when target keys identify postings.
    # Workday routing keys can be shorter than the saved requisition. Some career sites publish IDs only on the page.
    keys_match = kind != "workday" and (not known or not known.keys().isdisjoint(keys.values()))
    # A site can list tens of thousands of pages, and its read can wait hours on the few it fetches. Hundreds of reads
    # are in flight at once, so each keeps only those few. Workday's closure check still needs its whole listing.
    keys = {target: keys[target] for target in selected if target in keys}
    if kind != "workday":
        targets = None
    closed_targets = set()
    for target, row in _fetch_details(source, adapter.fetch_detail, selected):
        try:
            if isinstance(row, Exception):
                raise row
            if row is not None:
                rows.append(row)
            elif kind == "workday":
                closed_targets.add(target)
            if row is None and target in keys:
                gone = keys[target] in known
                if not gone or kind != "workday":
                    (read.gone if gone else read.without_posting).add(keys[target])
        except career.MissingPostingSchema as exc:
            missing_schema[target] = exc
        except source_http.ReadStopped as exc:
            error = exc  # Preserve what was fetched before the stop.
        except (OSError, ValueError) as exc:
            key = keys.get(target)
            if isinstance(exc, career.PageWithoutPosting) and key in known:
                # A known page that drops its markup, or serves a bot check, keeps its posting until
                # that posting's own validThrough passes.
                if adapter.expired(known[key]["raw"]):
                    read.gone.add(key)
                else:
                    reused[key] = known[key]
                continue
            if key is not None and keys_match and not _throttled(source, exc):
                # One broken ad preserves its last known posting. The crawl can still close unlisted ads.
                failed_pages.append((key, exc))
                if key in known:
                    reused[key] = known[key]
                continue
            # Keep a throttle as the cause, so the board still gets its second pass, unless the read
            # was stopped, which keeps what it fetched instead.
            if error is None or (_throttled(source, exc) and not isinstance(error, source_http.ReadStopped)
                                 and (getattr(exc, "attempted", False) or not _throttled(source, error))):
                error = exc
    if missing_schema and not isinstance(error, source_http.ReadStopped):
        unresolved = {req: missing_schema[path] for req, path in exact.items() if path in missing_schema}
        try:
            for row in adapter.read_board(source, requisitions=unresolved):
                rows.append(row)
                del unresolved[row["id"]]
                if not unresolved:
                    break
        except (OSError, ValueError) as exc:
            error = error or exc
        # A page without structured data and absent from the feed is still unverified.
        error = error or next(iter(unresolved.values()), None)
    # A run of failures with no successful detail indicates a board failure. Retry all of its failed new pages.
    all_failed = len(failed_pages) >= FAILED_PAGES_FLOOR and not rows
    if all_failed:
        error = error or failed_pages[0][1]
    for key, exc in failed_pages:
        if key not in known:
            (read.retry if all_failed or source_http.transient(exc) else read.without_posting).add(key)
    if read.fetched is None:
        read.fetched = {}
    for posting in normalize_board_rows(source, rows):
        key = posting["key"]
        read.fetched[key] = reused[key] = posting
    postings = list(reused.values())
    # A moving listing may have missed a gone page's live alternate.
    closed = (workday.confirmed_closures(source, targets, closed_targets, known.items())
              if closed_targets and listing_error is None else ())
    if error:
        if not postings and not closed:
            raise error
        raise PartialBoardRead(postings, error, closed_keys=closed)
    read.gone.update(closed)
    return postings


def collect_changes(source, since):
    """Read a change feed after since, or whole when since is None, as batches of postings, removed posting keys,
    and the time each batch reads through. A batch of a whole read has no removals (None), and only its last batch
    reads through a time."""
    kind = source["kind"]
    source = {**source, "url": validate_source(kind, source["url"])}
    for rows, removed, through in ADAPTERS[kind].read_changes(source, since):
        yield (normalize_board_rows(source, rows),
               None if removed is None else [posting_key(kind, source["url"], req.lower()) for req in removed], through)


def _job_url(value):
    parts = https_parts(value)
    return urlunsplit(("https", parts.netloc.lower(), parts.path, parts.query, ""))


def normalize_board_rows(source, rows):
    """Normalize rows that supply their own employer, keeping one posting per key."""
    postings = {}
    fallback = UNDISCLOSED_EMPLOYER if ADAPTERS[source["kind"]].feed else source["name"]
    for row in rows:
        posting = _normalize({**source, "company": career.employer_name(row.get("company")) or fallback}, row)
        postings[posting["key"]] = posting
    return list(postings.values())


# Raw fields that carry the posting's body. The normalized description owns that text, so a saved posting keeps only
# the raw fields that facts, location, expiry, pay and identity read.
TITLE_CHARS = 300  # Real titles we hold run to about 200 characters.


def _normalize(source: dict, raw: dict) -> dict:
    kind = source["kind"]
    adapter = ADAPTERS[kind]
    # A title is one line. Some sites put the ad's body in it, often after a location line, so its lines join and it is
    # cut to a length the openings' employer and title index takes; otherwise the whole save fails.
    title = plain(raw.get("title") or raw.get("text") or "").replace("\n", " ")[:TITLE_CHARS]
    url = _job_url(raw.get("jobUrl") or raw.get("absolute_url") or raw.get("hostedUrl") or raw.get("url") or "")
    try:
        application_url = _job_url(raw.get("applyUrl") or raw.get("applicationUrl") or raw.get("application_url"))
    except ValueError:
        application_url = None
    description = adapter.description(raw)
    labels, evidence = posting_location(kind, raw)
    # Workable identifies an opening by its shortcode. Public links vary its case.
    stable_id = str(raw.get("id") or raw.get("shortcode") or "").strip().lower() or url
    return {
        "key": posting_key(kind, source["url"], stable_id), "title": title, "company": source.get("company") or source["name"],
        "url": url, "application_url": application_url, "location": " | ".join(labels) or "Not disclosed",
        "location_evidence": evidence, "description": description,
        "salary": adapter.pay_text(raw) or "Not disclosed", "raw": stored_inputs(kind, raw),
    }

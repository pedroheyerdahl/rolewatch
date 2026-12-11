"""Collect and normalize postings from supported public boards."""
from concurrent.futures import FIRST_COMPLETED, CancelledError, ThreadPoolExecutor, wait
from contextvars import copy_context
from itertools import islice
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import urlunsplit

from . import source_http
from .boards import (ADAPTERS, ENTERPRISE_KINDS, UNDISCLOSED_EMPLOYER, career, posting_key,
                     posting_location, validate_source, with_greenhouse_pay, workday)
from .boards.common import MovingListing, exact_routes, https_parts, plain

# Pages whose last read failed in passing get at most this fraction (1/n) of a read's new-page budget.
RETRY_SHARE = 5
# A read whose detail pages all failed, at least this many, failed as a whole.
FAILED_PAGES_FLOOR = 5


class PartialBoardRead(Exception):
    def __init__(self, postings, error, *, closed_requisitions=()):
        self.postings = postings
        self.closed_requisitions = frozenset(closed_requisitions)
        super().__init__(f"{type(error).__name__}: {error}")
        self.__cause__ = error


def _board_result(future):
    failure = future.exception()
    if isinstance(failure, PartialBoardRead):
        return failure.postings, failure
    return ((), failure) if failure else (future.result(), None)


def _throttled(source, cause):
    if isinstance(cause, workday.WorkdayRateLimited):
        return True
    return source["kind"] in ENTERPRISE_KINDS and isinstance(cause, HTTPError) and cause.code in (429, 503)


def collect_boards(checks, collect_board, *, check_cancelled=None, concurrency=4, workday_wait=workday.INLINE_WAIT):
    """Read boards in order with up to concurrency in flight, then give throttled enterprise boards a second pass.

    A Workday request waits up to workday_wait seconds for its egress lane, or as long as the lane rests when None."""
    deferred, pending, fetching = [], iter(checks), {}
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        while True:
            starting = list(islice(pending, concurrency - len(fetching)))
            if starting and check_cancelled:
                check_cancelled()
            for source, options in starting:
                if check_cancelled and source["kind"] == "workday":
                    call_context = workday.request_context(check_cancelled, max_wait=workday_wait)
                else:
                    call_context = copy_context()
                future = pool.submit(call_context.run, collect_board, source, **options)
                fetching[future] = source, options, monotonic()
            if not fetching:
                break
            # A slow board holds only its own slot, so the next board starts as soon as any read ends.
            for future in wait(fetching, return_when=FIRST_COMPLETED).done:
                source, options, started = fetching.pop(future)
                postings, failure = _board_result(future)
                cause = failure.__cause__ if isinstance(failure, PartialBoardRead) else failure
                if _throttled(source, cause):
                    closed = failure.closed_requisitions if isinstance(failure, PartialBoardRead) else frozenset()
                    deferred.append((getattr(cause, "attempted", True), source, options, started, postings, closed))
                else:
                    yield source, round((monotonic() - started) * 1000), postings, failure

        # The whole pass shares one wait, so retrying many boards, or one board's many requests, stays bounded.
        retry = workday.request_context(check_cancelled, max_wait=None, wait_in_all=workday.RETRY_WAIT)
        # Check boards that found their lane resting before retrying the boards that drew the 429.
        for _, source, options, started, earlier, closed in sorted(deferred, key=lambda item: item[0]):
            if check_cancelled:
                check_cancelled()
            postings, failure = _board_result(pool.submit(retry.run, collect_board, source, **options))
            if isinstance(failure, (OSError, ValueError, PartialBoardRead)):
                if earlier:
                    # An incomplete retry cannot invalidate openings verified before the cooldown.
                    postings = list({posting["key"]: posting for posting in (*earlier, *postings)}.values())
                if earlier or closed:
                    if isinstance(failure, PartialBoardRead):
                        closed |= failure.closed_requisitions
                        failure = failure.__cause__
                    failure = PartialBoardRead(postings, failure, closed_requisitions=closed)
            yield source, round((monotonic() - started) * 1000), postings, failure


def collect(source: dict, *, exact_urls=(), known_urls=(), skip_titles=None, known_keys=(),  # noqa: C901
            known_postings=None, refresh=None, without_posting=(), retry_pages=(), outcomes=None,
            saved_urls=()) -> list[dict]:
    """Fetch one ATS board and return its listed postings, normalized.

    With known_postings (posting key to posting), a detail board reuses those postings instead of reading
    their details again, and skips the pages listed in without_posting, except the ones refresh(key) selects.
    retry_pages, among those, are new pages whose last read failed in passing, the longest waiting first. A board with
    a new-page budget retries the longest waiting of them from a share of it, so pages that keep failing cannot keep
    its untried pages, or the other pages to retry, unread.
    outcomes, when given, collects the keys of known postings whose page now holds none ("gone"), of other pages
    that hold none ("without_posting") and of new pages to retry ("retry"). saved_urls, or else the known_postings URLs, are pages of openings a Workday
    listing may name without a link."""
    kind = source.get("kind")
    source = {**source, "url": validate_source(kind, source.get("url"))}
    adapter = ADAPTERS[kind]
    if adapter.read_board and not (exact_urls and adapter.fetch_detail):
        rows = adapter.read_board(source)
        # Detail boards and feeds name each row's employer.
        if adapter.fetch_detail or adapter.feed:
            return _normalize_board_rows(source, rows)
        return [_normalize(source, row) for row in rows]
    if adapter.fetch_detail:
        routes = exact_routes(source, adapter, exact_urls or known_urls, strict=bool(exact_urls))
        exact = tuple(routes) if kind == "workday" else dict(routes)
        options = ({"skip_titles": skip_titles, "known_keys": known_keys}
                   if kind == "workday" and not exact_urls and skip_titles else {})
        if kind == "workday" and not exact_urls:
            saved = saved_urls or [posting["url"] for posting in (known_postings or {}).values()]
            options["saved"] = tuple(exact_routes(source, adapter, saved, strict=False))
        listing_error = None
        try:
            targets = (adapter.detail_targets(source, exact, exact_only=bool(exact_urls), **options)
                       if adapter.detail_targets else sorted(exact.values()))
        except MovingListing as moving:
            if moving.targets is None:
                raise
            # The pages a moving listing named are read, but the read is partial, so it closes nothing it missed.
            targets, listing_error = moving.targets, moving
        reused, keys = {}, {}
        if known_postings is not None or adapter.new_detail_limit is not None:
            known_postings = known_postings or {}
            unread, untried = [], 0
            limit = adapter.new_detail_limit
            # A page several listings name, such as two child sitemaps, is read at most once. Only the same target is
            # merged: two Workday pages can share a requisition and still be two postings.
            targets = list(dict.fromkeys(targets))
            keys = {target: posting_key(kind, source["url"], str(adapter.target_requisition(source, target)).lower())
                    for target in targets}
            listed = set(keys.values())
            # The pages to retry that waited longest get their share of the budget, so every one of them gets its
            # turn, and untried pages get the rest.
            retrying = [key for key in retry_pages if key in listed]
            retrying = set(retrying if limit is None else retrying[:max(1, limit // RETRY_SHARE)])
            for target in targets:
                key = keys[target]
                retry = key in retry_pages
                if (key in known_postings or key in without_posting) and not retry:
                    if not refresh(key):
                        if key in known_postings:
                            reused[key] = known_postings[key]
                        continue
                elif limit is not None:
                    # The rest are new to the index, so leaving them for the next crawl closes nothing.
                    no_room = key not in retrying if retry else untried == limit - len(retrying)
                    if no_room:
                        if outcomes is not None:
                            outcomes["unread_details"] = True
                        continue
                    untried += not retry
                unread.append(target)
            targets = unread
        rows, error = [], listing_error
        missing_schema, failed_pages = {}, []
        # Some career sites key a saved posting by an ID its page carries, not by its link, so no page key matches a
        # known posting. A failed page there may be a known posting the read would close, so it still fails the read.
        # Workday keeps a saved requisition beside a shorter routing one, so a failed Workday page cannot be matched to
        # its saved posting either.
        keys_match = not known_postings or (kind != "workday" and not known_postings.keys().isdisjoint(keys.values()))
        closed_targets = set()
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = [pool.submit(copy_context().run, adapter.fetch_detail, source, target) for target in targets]
            try:
                for target, future in zip(targets, futures, strict=True):
                    try:
                        row = future.result()
                        if row is not None:
                            rows.append(row)
                        elif kind == "workday":
                            closed_targets.add(target)
                        if row is None and outcomes is not None and target in keys:
                            gone = keys[target] in known_postings
                            outcomes.setdefault("gone" if gone else "without_posting", set()).add(keys[target])
                    except career.MissingPostingSchema as exc:
                        missing_schema[target] = exc
                    except source_http.ReadStopped as exc:
                        error = exc  # The read ends with what it fetched, whatever else failed before the stop.
                    except (OSError, ValueError) as exc:
                        key = keys.get(target)
                        if isinstance(exc, career.PageWithoutPosting) and key in known_postings:
                            # A known page that drops its markup, or serves a bot check, keeps its posting until
                            # that posting's own validThrough passes.
                            if adapter.expired(known_postings[key]["raw"]):
                                if outcomes is not None:
                                    outcomes.setdefault("gone", set()).add(key)
                            else:
                                reused[key] = known_postings[key]
                            continue
                        if key is not None and keys_match and not _throttled(source, exc):
                            # The listing still names a page whose read failed, so the read stays complete and one
                            # broken page, such as an ad with an empty body, cannot keep the board from ever closing
                            # what it no longer lists. A known posting keeps its last read until its page answers. A
                            # new page that failed for good waits like a page without a posting, so it does not hold
                            # back newer pages, and one that may answer next time is retried by the next crawl.
                            failed_pages.append((key, exc))
                            if key in known_postings:
                                reused[key] = known_postings[key]
                            continue
                        # Keep a throttle as the cause, so the board still gets its second pass, unless the read
                        # was stopped, which keeps what it fetched instead.
                        if error is None or (_throttled(source, exc) and not isinstance(error, source_http.ReadStopped)
                                             and (getattr(exc, "attempted", False) or not _throttled(source, error))):
                            error = exc
            except CancelledError:
                pool.shutdown(cancel_futures=True)
                raise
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
        # Every page failing reads as a broken reader or a blocked board, not as broken ads, so the read is partial,
        # closes nothing, counts toward the source's pause and retries those pages next crawl.
        all_failed = len(failed_pages) >= FAILED_PAGES_FLOOR and not rows
        if all_failed:
            error = error or failed_pages[0][1]
        if outcomes is not None:
            for key, exc in failed_pages:
                if key not in known_postings:
                    outcomes.setdefault("retry" if all_failed or source_http.transient(exc) else "without_posting",
                                        set()).add(key)
        postings = list({**reused, **{posting["key"]: posting for posting in _normalize_board_rows(source, rows)}}.values())
        if error:
            # A moving listing may have missed a gone page's live alternate, so its read closes nothing.
            closed = (workday.confirmed_closures(source, exact, targets, closed_targets)
                      if closed_targets and listing_error is None else ())
            if not postings and not closed:
                raise error
            raise PartialBoardRead(postings, error, closed_requisitions=closed)
        return postings

    raise ValueError(f"{kind} boards are read through their change feed")


def collect_changes(source, since):
    """Read a change feed after since, or whole when since is None, as batches of postings, removed posting keys,
    and the time each batch reads through. A batch of a whole read has no removals (None), and only its last batch
    reads through a time."""
    kind = source["kind"]
    source = {**source, "url": validate_source(kind, source["url"])}
    for rows, removed, through in ADAPTERS[kind].read_changes(source, since):
        yield (_normalize_board_rows(source, rows),
               None if removed is None else [posting_key(kind, source["url"], req.lower()) for req in removed], through)


def _job_url(value):
    parts = https_parts(value)
    return urlunsplit(("https", parts.netloc.lower(), parts.path, parts.query, ""))


def _normalize_board_rows(source, rows):
    postings = {}
    fallback = UNDISCLOSED_EMPLOYER if ADAPTERS[source["kind"]].feed else source["name"]
    for row in rows:
        posting = _normalize({**source, "company": career.employer_name(row.get("company")) or fallback}, row)
        postings[posting["key"]] = posting
    return list(postings.values())


# Raw fields that carry the posting's body. The normalized description owns that text, so a saved posting keeps only
# the raw fields that facts, location, expiry, pay and identity read.
BODY_FIELDS = ("content", "description", "descriptionHtml", "descriptionPlain", "descriptionBody",
               "descriptionBodyPlain", "opening", "openingPlain", "lists", "additional", "additionalPlain", "jobAd",
               "jobPostingInfo.jobDescription", "jobPosting.description",
               # Oracle's description sections, and the internal copies of two of them that no reader uses.
               "requisition.ExternalDescriptionStr", "requisition.ExternalResponsibilitiesStr",
               "requisition.ExternalQualificationsStr", "requisition.CorporateDescriptionStr",
               "requisition.InternalResponsibilitiesStr", "requisition.InternalQualificationsStr")


def without_body(raw: dict) -> dict:
    raw = dict(raw)
    for field in BODY_FIELDS:
        parent, _, child = field.rpartition(".")
        if not parent:
            raw.pop(child, None)
        elif isinstance(raw.get(parent), dict) and child in raw[parent]:
            raw[parent] = {key: value for key, value in raw[parent].items() if key != child}
    return raw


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
    labels, workplace, evidence = posting_location(kind, raw)
    salary, cap = adapter.salary(raw)
    if cap and salary == "Not disclosed":
        salary = f"{cap[0]} {cap[1]:,.2f}".removesuffix(".00") + " maximum per year"
    # Workable identifies an opening by its shortcode. Public links vary its case.
    stable_id = str(raw.get("id") or raw.get("shortcode") or "").strip().lower() or url
    return {
        "key": posting_key(kind, source["url"], stable_id), "title": title, "company": source.get("company") or source["name"],
        "url": url, "application_url": application_url, "location": " | ".join(labels) or "Not disclosed",
        "location_evidence": evidence, "description": description,
        "salary": salary, "salary_cap": {"currency": cap[0], "annual_maximum": cap[1]} if cap else None,
        "workplace": workplace, "raw": without_body(raw),
    }


def enrich_greenhouse_pay(source, posting):
    """Fetch pay for a selected Greenhouse posting and preserve its public fields."""
    source_url = validate_source("greenhouse", source.get("url"))
    raw = posting.get("raw") or {}
    identifier = str(raw.get("id") or "")
    if not identifier.isdecimal():
        raise ValueError("Invalid Greenhouse posting ID")
    detail = source_http.fetch_json(f"{source_url}/{identifier}?pay_transparency=true", timeout=5, max_bytes=2_000_000)
    if not isinstance(detail, dict) or str(detail.get("id")) != identifier:
        raise ValueError("Invalid Greenhouse posting detail")
    return with_greenhouse_pay(posting, detail.get("pay_input_ranges"))

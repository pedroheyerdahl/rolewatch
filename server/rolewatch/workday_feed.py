"""Read Stapply's daily Workday dataset into the index beside our own Workday reads (idx-4g).

Each row is an employer's own Workday posting, seen through the dataset, so it is saved under the Workday site that
publishes it, keyed by its requisition as our detail read keys it. The dataset lists postings from Workday's search
results, so a row carries only the fields Workday's listing gives: title, requisition, location labels, remote type,
time type and start date. Its description comes from the posting's page. Stapply's derived columns (country,
workplace type, remote flag) never become board facts, because Rolewatch reads where a job hires itself.

A present posting a site's rows leave out becomes a closure candidate, which our own Workday reads check when a
workspace needs it (see index_crawl.check_closure_candidates). The third file in a row to leave it out closes it, and a
later file that lists it reopens it."""
import argparse
import contextlib
import hashlib
import json
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict
from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextvars import copy_context
from datetime import datetime, timedelta, UTC
from pathlib import Path
from urllib.parse import urlsplit

import psycopg

from . import index_store, source_http, store
from .boards import ats_lead, board_identity, posting_key, url_identity_key, workday
from .boards.common import opening_path, url_parts
from .collector import _normalize
from .config import workday_feed_enabled
from .index_crawl import INDEX_WRITERS
from .store import bind_connection_pool, connection_pool, db
from .telemetry import event, failure_reason

DATASET = "stapply_workday"
MANIFEST_URL = "https://storage.stapply.ai/jobs/v1/manifest.json"
COLUMNS = ("url", "title", "company", "description", "requisition_id", "fetched_at", "locations", "raw")
# A new file is published once a day, at about 14:30 UTC. Checking hourly picks it up within the hour.
CHECK_EVERY = timedelta(hours=1)
HELD_RETRY = timedelta(minutes=1)
# A claim is a lease the importing worker renews every RENEW_SECONDS while its import runs. One that lapses, from a
# worker killed outright or unable to reach the database to release it, is free to the next check after LEASE.
# feed_files.started_at, set at each claim and renewal, is the lease's token: a worker renews, releases and finishes
# the file only while the token is still the one it last wrote, so a worker whose lease was taken over can't clear or
# finish the new holder's.
LEASE = timedelta(minutes=10)
RENEW_SECONDS = 60


class ClaimLost(Exception):
    """Another worker took over the file after this worker's lease lapsed."""


def _held(conn, claim, sql, *args):
    """Run an UPDATE of the claimed file while the claim is still this worker's, keeping its token current."""
    row = conn.execute(f"UPDATE rolewatch_index.feed_files SET {sql} WHERE id=%s AND started_at=%s RETURNING started_at",
                       (*args, claim["id"], claim["started_at"])).fetchone()
    if row is None:
        raise ClaimLost
    claim["started_at"] = row["started_at"]


FEED_LOCK = 111941
_checked_at = None  # When this worker last checked the manifest.
# Postings per save transaction. A new opening holds an advisory lock per key until commit, and PostgreSQL's shared
# lock table holds about 6,400 by default across connections, so a site's rows save in slices.
BATCH = 200


def latest_file():
    """The dataset's current Workday file, as the manifest describes it. The manifest overwrites one URL daily."""
    # The dataset is a download, not a crawl, so neither request carries the crawler's identity.
    manifest = json.loads(source_http.read_response(
        source_http.build_request(MANIFEST_URL, "application/json", crawler=False), 25))
    entry = manifest["by_ats"]["workday"]
    return {"url": entry["parquet"], "sha256": entry["parquet_sha256"],
            "published": datetime.fromisoformat(manifest["generated_at"]).date()}


def download(file, directory):
    """Stream the file to directory and check its hash, so an import is pinned to the file the manifest named."""
    path, digest = Path(directory) / "workday.parquet", hashlib.sha256()
    with source_http.open_response(source_http.build_request(file["url"], "application/octet-stream", crawler=False),
                                  120) as body, \
            path.open("wb") as out:
        while chunk := body.read(1 << 20):
            digest.update(chunk)
            out.write(chunk)
    if digest.hexdigest() != file["sha256"]:
        raise ValueError("The Workday dataset file does not match its manifest hash")
    return path


def file_sha256(path):
    with Path(path).open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def file_rows(path, columns=COLUMNS, start=0):
    """The file's rows a row group at a time from group start, so the worker never holds the whole file."""
    import pyarrow.parquet as pq  # Only the dataset reader needs Parquet.

    parquet = pq.ParquetFile(path)
    for group in range(start, parquet.num_row_groups):
        yield parquet.read_row_group(group, columns=list(columns)).to_pylist()


def _json(value, kind):
    try:
        parsed = json.loads(value) if value else kind()
    except ValueError:
        return kind()
    return parsed if isinstance(parsed, kind) else kind()


def row_site(row):
    """The site board a row's posting is on, its requisition as our detail read keys it, and when it was seen."""
    lead = ats_lead(row.get("url") or "")
    if not lead or lead[0]["kind"] != "workday":
        return None
    parts = url_parts(row["url"])
    requisition = (row.get("requisition_id") or "").strip() or workday.ADAPTER.url_requisition(parts, opening_path(parts))
    try:
        seen = datetime.fromisoformat(row["fetched_at"])
    except (TypeError, ValueError):
        return None
    if not requisition:
        return None
    return lead[0], requisition, seen if seen.tzinfo else seen.replace(tzinfo=UTC)


def posting(source, row, requisition):
    """A row as the posting our detail read would save, from the Workday fields the row carries.

    The row's location labels are Workday's own, the first the primary one. Their country codes are Stapply's, so the
    posting has no country, as a Workday payload without one."""
    raw = _json(row.get("raw"), dict)
    labels = [place["label"] for place in sorted(_json(row.get("locations"), list),
                                                 key=lambda place: not (isinstance(place, dict)
                                                                        and place.get("is_primary")))
              if isinstance(place, dict) and isinstance(place.get("label"), str) and place["label"].strip()]
    info = {"jobReqId": requisition, "title": row["title"], "jobDescription": row["description"],
            "location": labels[0] if labels else None, "additionalLocations": labels[1:],
            "remoteType": raw.get("remoteType"), "timeType": raw.get("timeType"), "startDate": raw.get("startDate")}
    detail = workday.detail_row({key: value for key, value in info.items() if value not in (None, [])}, row["url"])
    return _normalize({**source, "company": source["name"]}, detail)


def _employer(row):
    # Stapply names a company by its tenant, with a site after it in parentheses.
    return (row.get("company") or "").partition(" (")[0].strip() or urlsplit(row["url"]).hostname.split(".")[0]


def _known(conn, sites):
    """The index source of each site the index knows, by board_identity: a file may spell one site several ways."""
    return {board_identity("workday", row["url"]): dict(row) for row in conn.execute("""
        SELECT id,kind,url,employer AS name FROM rolewatch_index.sources
        WHERE kind='workday' AND state<>'retired' AND lower(url)=ANY(%s)""", (list(sites),))}


def _sources(conn, boards):
    """The index source of each site, by its identity, registering the sites the index lacks. boards maps each site
    to its URL as the file first spelled it and its employer."""
    for url, name in boards.values():
        index_store.register_source(conn, "workday", url, name, "workday_feed")
    return _known(conn, boards)


def import_file(path, *, dry_run=False, file_id=None):  # noqa: C901
    """Save a file's rows under their sites, then count a miss for what each site's rows left out.

    The first pass reads only the identity columns, to know each site's rows before any candidate is marked. A dry run
    counts what the import would add without writing. With the file's feed_files ID, each saved row group is recorded,
    so an import a deploy stopped resumes after the last one; its counts then cover only the groups it saved."""
    listed, snapshot, newest, boards = defaultdict(set), {}, {}, {}
    for rows in file_rows(path, ("url", "requisition_id", "fetched_at", "company")):
        for row in rows:
            if (site := row_site(row)) is None:
                continue
            board, requisition, seen = site
            key = board_identity("workday", board["url"])
            listed[key].update((posting_key("workday", board["url"], requisition.lower()), url_identity_key(row["url"])))
            snapshot[key] = min(snapshot.get(key, seen), seen)
            newest[key] = max(newest.get(key, seen), seen)
            boards.setdefault(key, (board["url"], _employer(row)))
    with db(control=True) as conn:
        known = _known(conn, listed)
    summary = {"sites": len(listed), "new_sites": len(set(listed) - known.keys()),
               "rows": sum(len(keys) for keys in listed.values()) // 2}
    if dry_run:
        return summary
    with db(control=True) as conn:
        sources = _sources(conn, boards)
        saved_groups = conn.execute("SELECT saved_groups FROM rolewatch_index.feed_files WHERE id=%s",
                                    (file_id,)).fetchone()["saved_groups"] if file_id else 0
    totals = defaultdict(int)

    def save(sites):
        counts = defaultdict(int)
        for source, rows in sites.values():
            batch = list(rows.values())
            for start in range(0, len(batch), BATCH):
                part = batch[start:start + BATCH]
                saved = index_store.save_feed_rows(source, [posting for posting, _ in part],
                                                   {posting["key"]: seen for posting, seen in part})
                for field, count in saved.items():
                    counts[field] += count
        return counts

    with ThreadPoolExecutor(max_workers=INDEX_WRITERS) as writers:
        for group, rows in enumerate(file_rows(path, start=saved_groups), saved_groups):
            store.check_worker_stopping()
            by_tenant = defaultdict(dict)
            for row in rows:
                if (site := row_site(row)) is None or not row.get("title") or not row.get("description"):
                    totals["unusable_rows"] += site is not None
                    continue
                board, requisition, seen = site
                # A site whose only source is retired has no source to save to.
                if (source := sources.get(board_identity("workday", board["url"]))) is None:
                    continue
                saved = posting(source, row, requisition)
                tenant = by_tenant[saved["key"].rpartition(":")[0]]
                # A site can list a requisition twice, also under two spellings of its URL: the newest row wins.
                site_rows = tenant.setdefault(source["id"], (source, {}))[1]
                if saved["key"] not in site_rows or seen > site_rows[saved["key"]][1]:
                    site_rows[saved["key"]] = saved, seen
            # A tenant's sites share its requisitions, so one writer saves them in turn. Writers on different tenants
            # never lock the same openings.
            for counts in writers.map(lambda sites: copy_context().run(save, sites), by_tenant.values()):
                for field, count in counts.items():
                    totals[field] += count
            if file_id:
                with db(control=True) as conn:
                    # Progress never goes back, should an import still running past its lease's takeover save late.
                    conn.execute("UPDATE rolewatch_index.feed_files SET saved_groups=GREATEST(saved_groups,%s) WHERE id=%s",
                                 (group + 1, file_id))
    marks = Counter(new_candidates=0, feed_closed=0, feed_reopened=0, sites_below_drop_guard=0)
    for site, source in sources.items():
        with db(control=True) as conn:
            marked = index_store.mark_feed_candidates(conn, source["id"], listed[site], snapshot[site], newest[site])
        marks.update(marked or {"sites_below_drop_guard": 1})
    return {**summary, **totals, **marks,
            "snapshot_at": max(snapshot.values()).isoformat() if snapshot else None}


def _import_apart(claim, summary_path):
    """Download and import the claimed file in a process of its own. The import is CPU-bound Python: inside the
    worker it shared one interpreter lock with the crawl and screening, used at most one core, and saved ~600 rows a
    minute against ~8,000 alone. A stopping worker stops it in either phase, so a stalled download never outlives the
    worker's drain with the file still claimed, and a worker that loses its lease stops it."""
    child = subprocess.Popen([sys.executable, "-m", __name__, "--file-id", str(claim["id"]), "--summary", str(summary_path)],
                             cwd=Path(__file__).parent.parent)
    renewed = time.monotonic()
    try:
        while child.poll() is None:
            store.check_worker_stopping()
            if time.monotonic() - renewed >= RENEW_SECONDS:
                # A renewal the database refuses is retried at the next poll; the lease outlasts several.
                with contextlib.suppress(psycopg.Error), db(control=True) as conn:
                    _held(conn, claim, "started_at=clock_timestamp()")
                    renewed = time.monotonic()
            with contextlib.suppress(subprocess.TimeoutExpired):
                child.wait(timeout=5)
    finally:
        if child.poll() is None:
            child.terminate()
            child.wait()
    if child.returncode:
        store.check_worker_stopping()  # A child that failed as the worker stops, a download cut short say, is a stop.
        raise RuntimeError(f"Workday file import exited with {child.returncode}")
    return json.loads(summary_path.read_text())


def feed_tick(*, now=None):
    """Import the dataset's file once a day when it is new, under a lock so one worker imports it."""
    global _checked_at
    now = now or datetime.now(UTC)
    if not workday_feed_enabled() or (_checked_at is not None and now - _checked_at < CHECK_EVERY):
        return None
    # Every manifest check counts, so an unchanged file or a failing manifest waits an hour like a new file.
    _checked_at = now
    try:
        file = latest_file()
    except (OSError, ValueError, KeyError, TypeError) as exc:
        # Checked again next hour, and the workday_feed_stale watchdog alerts if no file lands for days.
        event("workday_manifest_unavailable", level="warn", reason=failure_reason(exc))
        return None
    with db(control=True) as conn:
        if not conn.execute("SELECT pg_try_advisory_xact_lock(%s) AS locked", (FEED_LOCK,)).fetchone()["locked"]:
            return None
        claimed = conn.execute("""
            INSERT INTO rolewatch_index.feed_files (dataset,published,url,sha256) VALUES (%s,%s,%s,%s)
            ON CONFLICT (dataset,sha256) DO UPDATE SET started_at=now(),url=EXCLUDED.url
                WHERE feed_files.finished_at IS NULL AND feed_files.started_at<now()-%s
            RETURNING id,started_at""", (DATASET, file["published"], file["url"], file["sha256"], LEASE)).fetchone()
        held = claimed is None and conn.execute("""
            SELECT EXISTS (SELECT FROM rolewatch_index.feed_files WHERE dataset=%s AND sha256=%s AND finished_at IS NULL)
            AS held""", (DATASET, file["sha256"])).fetchone()["held"]
    if claimed is None:
        if held:
            # Another worker holds it, often one a deploy is stopping, which releases it within its drain. Check again
            # in a minute rather than an hour.
            _checked_at = now - CHECK_EVERY + HELD_RETRY
        return None
    try:
        with tempfile.TemporaryDirectory() as directory:
            summary = _import_apart(claimed, Path(directory) / "summary.json")
        with db(control=True) as conn:
            _held(conn, claimed, "finished_at=now(),summary=%s,snapshot_at=%s", json.dumps(summary),
                  summary["snapshot_at"])
    except ClaimLost:
        event("workday_feed_lost", level="warn")
        return None
    except Exception as exc:
        stopping = isinstance(exc, CancelledError)
        if not stopping:
            event("workday_feed_failed", level="error", reason=failure_reason(exc))
        # An import that ends unfinished gives up its lease, so the next check resumes it after its last saved row
        # group: at once on the next worker when this one is stopping (a deploy, say), and within the hour after a
        # failure. A release the database refuses leaves the lease to lapse instead.
        with contextlib.suppress(psycopg.Error, ClaimLost), db(control=True) as conn:
            _held(conn, claimed, "started_at='epoch'")
            if stopping:
                event("workday_feed_released", reason="worker_stopping")
        if stopping:
            raise
        return None
    event("workday_feed_imported", **summary)
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description="Import a Workday dataset file into the index, or count what an "
                                                 "import would add.")
    parser.add_argument("path", type=Path, nargs="?", help="A downloaded file, pinned by its hash in the report.")
    parser.add_argument("--dry-run", action="store_true", help="Count sites and rows without writing.")
    parser.add_argument("--summary", type=Path, help="Write the summary here instead of printing it.")
    parser.add_argument("--file-id", type=int, help="Download the feed_files row's file and import it, recording and "
                                                    "resuming its saved row groups.")
    args = parser.parse_args(argv)
    if (args.path is None) == (args.file_id is None):
        # A file ID downloads its own file, so a checkpoint only ever counts row groups of the file it names.
        parser.error("give either a downloaded file or --file-id")
    with connection_pool(max_size=INDEX_WRITERS + 2) as pool, bind_connection_pool(pool), \
            tempfile.TemporaryDirectory() as directory:
        if args.path is None:
            with db(control=True) as conn:
                file = conn.execute("SELECT url,sha256 FROM rolewatch_index.feed_files WHERE id=%s",
                                    (args.file_id,)).fetchone()
            args.path = download(file, directory)
        summary = import_file(args.path, dry_run=args.dry_run, file_id=args.file_id)
        if args.summary:
            args.summary.write_text(json.dumps(summary))
        else:
            print(json.dumps({"sha256": file_sha256(args.path), **summary}, indent=2))


if __name__ == "__main__":
    main()

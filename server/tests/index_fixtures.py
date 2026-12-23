from datetime import UTC, datetime, timedelta
from itertools import islice
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest

from rolewatch import (index_crawl, index_facts, index_match, index_openings, index_sources, index_store, index_text,
                       index_version, source_http, store)

BOARD = "https://boards-api.greenhouse.io/v1/boards/acme/jobs"
OTHER_BOARD = "https://boards-api.greenhouse.io/v1/boards/globex/jobs"
SLOT = datetime(2026, 12, 7, 5, tzinfo=UTC)
ACME_JOB = "https://job-boards.greenhouse.io/acme/jobs/"


def listing(number, **changes):
    return {"id": number, "title": f"Engineer {number}", "updated_at": "2026-12-01T00:00:00Z",
            "absolute_url": f"{ACME_JOB}{number}",
            "content": "Build data pipelines.", "location": {"name": "Remote"}, **changes}


@pytest.fixture
def boards(disposable_database, monkeypatch):
    """Serve each board's stubbed listing. A value that is an exception fails the read."""
    state = SimpleNamespace(rows={}, reads=[])

    def fetch(url, **_):
        board = url.split("?")[0]
        state.reads.append(board)
        rows = state.rows[board]
        if isinstance(rows, Exception):
            raise rows
        return {"jobs": rows}

    monkeypatch.setattr(source_http, "fetch_json", fetch)
    monkeypatch.setattr(index_crawl, "model_configured", lambda: False)
    # The check runs here in the test's own process, where its steps can be faked.
    monkeypatch.setattr(index_facts, "_check_apart", index_facts.check_open_postings)
    with store.db(control=True) as conn:
        for name, url in (("Acme", BOARD), ("Globex", OTHER_BOARD)):
            index_sources.register_source(conn, "greenhouse", url, name, "workspace")
            state.rows[url] = []
    return state


def crawl(hours=0, scope="boards"):
    """Run the scope's crawl for the slot that many hours after SLOT, as if it were that slot now, so a rolling run
    reads until the next slot's."""
    now, due_slot = SLOT + timedelta(hours=hours), index_sources.due_slot
    with patch.object(index_sources, "due_slot", lambda _: due_slot(now)):
        index_crawl.crawl_tick(uuid4(), scope, now=now)


def index_rows(sql, *args):
    with store.db(control=True) as conn:
        return index_text.describe(conn, conn.execute(sql, args))


def index_postings(sql, *args):
    """Rows of posting_versions, each posting with its stored description: the query selects description_digest."""
    with store.db(control=True) as conn:
        rows = conn.execute(sql, args).fetchall()
        for row in rows:
            row["description_body"] = row["description_digest"] and conn.execute(
                "SELECT body FROM rolewatch_index.texts WHERE digest=%s", (row["description_digest"],)).fetchone()["body"]
        return index_text.describe(conn, rows)


def openings():
    return {row["title"]: row["state"] for row in index_rows("SELECT title,state FROM rolewatch_index.openings")}


def index_posting(number, **changes):
    return {"key": f"custom:{number}", "url": f"https://careers.acme.example/jobs/{number}", "title": "Data Engineer",
            "company": "Acme", "location": "Remote", "description": "Build data pipelines.", "raw": {}, **changes}


def list_posting(conn, url, posting, seen_at=None):
    source = conn.execute("SELECT id,kind FROM rolewatch_index.sources WHERE url=%s", (url,)).fetchone()
    opening_id, _, _ = index_store.upsert_posting(conn, source["id"], posting,
        version=index_version.posting_version(source["kind"], posting),
        facts=index_version.read_board_facts(source["kind"], posting), seen_at=seen_at)
    index_openings.refresh_openings(conn, [opening_id])
    return opening_id


def claim(slot):
    with store.db(control=True) as conn:
        index_sources.queue_crawl(conn, slot, "boards")
        return index_sources.claim_crawl(conn, uuid4(), "boards")


WVU_SITES = [f"https://wvu.wd1.myworkdayjobs.com/wday/cxs/wvu/{site}/jobs" for site in ("WVUH", "Careers")]


def workday_posting(requisition, title, *, url_requisition=None, site="WVUH"):
    return {"key": f"workday:wvu.wd1.myworkdayjobs.com:wvu:{requisition.lower()}", "title": title,
            "url": f"https://wvu.wd1.myworkdayjobs.com/{site}/job/Morgantown/{title}_{url_requisition or requisition}",
            "company": "WVU Medicine", "location": "Morgantown", "description": "Care for patients."}


def ranked_scores(conn, vectors, settings, limit=None):
    order = index_match.ordered_candidates(conn, vectors, settings)
    return list(islice(order, limit))

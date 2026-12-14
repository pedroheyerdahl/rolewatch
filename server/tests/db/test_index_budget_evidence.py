from datetime import timedelta

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from rolewatch import description_facts
from rolewatch.evals import index_budget_evidence
from rolewatch.index_version import embedding_key, posting_version


def test_demand_counts_distinct_location_inputs_across_scopes(rollback_database, monkeypatch):
    location = description_facts.LOCATION_STEP
    start = index_budget_evidence.utc_day("2026-12-10")
    end = start + timedelta(days=2)
    step = "a" * 64
    unchanged = {"title": "Engineer", "description": "Build the index."}
    recurring = {"title": "Engineer", "description": "Build the service."}
    discovered = {"title": "Engineer", "description": "Build the source."}
    cached = {"title": "Analyst", "description": "Check the index."}
    with psycopg.connect(rollback_database, row_factory=dict_row) as conn, conn.transaction(force_rollback=True):
        monkeypatch.setattr(index_budget_evidence, "sql", lambda query: conn.execute(query).fetchall())

        def source(kind, origin, created):
            return conn.execute("""
                INSERT INTO rolewatch_index.sources (kind,url,employer,origin,created_at)
                VALUES (%s,%s,'Example',%s,%s) RETURNING id
            """, (kind, f"https://{kind}.example", origin, created)).fetchone()["id"]

        def reads(source_id, scope, at, postings, *, written=None, state="complete", step_end=None,
                  manual=False, error=None):
            run = conn.execute("""
                INSERT INTO rolewatch_index.crawl_runs (slot,state,scope,started_at,finished_at,source_ids)
                VALUES (%s,'complete',%s,%s,%s,%s) RETURNING id
            """, (at, scope, at, step_end or written or at, [source_id] if manual else None)).fetchone()["id"]
            conn.execute("""
                INSERT INTO rolewatch_index.crawl_steps (run_id,source_id,state,seen,finished_at,duration_ms,error)
                VALUES (%s,%s,%s,%s,%s,1000,%s)
            """, (run, source_id, state, len(postings), step_end or written or at, error))
            for posting in postings:
                version = posting_version("web", posting)
                opening = conn.execute("""
                    INSERT INTO rolewatch_index.openings (identity_keys,title,current_version)
                    VALUES ('{}',%s,%s) RETURNING id
                """, (posting["title"], version)).fetchone()["id"]
                conn.execute("""
                    INSERT INTO rolewatch_index.posting_versions
                        (opening_id,version,posting,source_id,seen_at,embedding_key,read_digest)
                    VALUES (%s,%s,%s,%s,%s,%s,%s)
                """, (opening, version, Jsonb(posting), source_id, written or at, embedding_key(posting),
                      description_facts.read_key(posting)))
                conn.execute("""INSERT INTO rolewatch_index.version_board_facts
                                (opening_id,version,revision,facts,location_digest) VALUES (%s,%s,'test','{}',%s)""",
                             (opening, version, description_facts.read_key(posting, location)))

        workday = source("workday", "workspace", start - timedelta(days=2))
        boards = source("ashby", "discovery", start)
        reads(workday, "workday", start - timedelta(days=1), [unchanged])
        reads(workday, "workday", start + timedelta(hours=5), [unchanged | {"metadata": True}, recurring, cached])
        reads(boards, "boards", start + timedelta(days=1, hours=17), [recurring, discovered], written=end)
        feed = source("jobtech", "feed", start)
        feed_posting = {"title": "Feed engineer", "description": "Build the feed."}
        reads(feed, "boards", start + timedelta(hours=5), [feed_posting], state="partial",
              written=start + timedelta(hours=6), step_end=start + timedelta(hours=8))
        reads(feed, "boards", start + timedelta(days=1, hours=5), [feed_posting | {"metadata": True}], state="partial")
        incomplete = source("oracle", "harvest", start - timedelta(days=2))
        reads(incomplete, "boards", start - timedelta(days=1), [unchanged], state="partial")
        reads(incomplete, "boards", start + timedelta(hours=10),
              [{"title": "Imported engineer", "description": "Build the import."}], state="partial")
        overlapped = source("greenhouse", "harvest", start)
        slot = start + timedelta(hours=6)
        reads(overlapped, "boards", slot, [], step_end=slot + timedelta(hours=2),
              error="Superseded by a newer read of this source")
        reads(overlapped, "boards", slot + timedelta(minutes=10),
              [{"title": "Manual engineer", "description": "Write during the scheduled run."}], manual=True)
        conn.execute("""
            INSERT INTO rolewatch_index.saved_facts (step_digest,read_digest,facts,saved_at)
            VALUES (%s,%s,'{}',%s)
        """, (step, description_facts.read_key(cached, location), start))

        # An old reader keyed by text and a newer one keyed by location evidence can cover the same opening.
        previous = "b" * 64
        for key in (description_facts.read_key(recurring), description_facts.read_key(discovered),
                    description_facts.read_key(discovered, location)):
            conn.execute("INSERT INTO rolewatch_index.saved_facts (step_digest,read_digest,facts) VALUES (%s,%s,'{}')",
                         (previous, key))
        counts, = index_budget_evidence.backlog(step, previous)
        assert counts["saved_at_active_step"] == 1
        assert counts["unread_old_step_rereads"] == 2
        assert counts["unread_other"] == counts["distinct_open"] - 3

        rows = index_budget_evidence.demand(step, start, end)
        by_kind = {row["kind"]: row for row in rows}
        assert set(by_kind) == {"jobtech", "oracle", "workday", "ashby"}
        feed_row = by_kind["jobtech"]
        assert feed_row["day"] == start.date()
        assert (feed_row["cohort"], feed_row["newly_uncached"]) == ("incomplete_change_feed", 1)
        oracle_row = by_kind["oracle"]
        assert (oracle_row["cohort"], oracle_row["newly_uncached"]) == ("never_completed_source", 1)
        recurring_row, new_source_row = by_kind["workday"], by_kind["ashby"]
        assert recurring_row["day"] == start.date()
        assert recurring_row["scope"] == "workday"
        assert recurring_row["cohort"] == "known_source"
        assert recurring_row["distinct_inputs"] == 3
        assert recurring_row["already_cached"] == 1
        assert recurring_row["existing_inputs_due"] == 1
        assert recurring_row["newly_uncached"] == 1
        assert new_source_row["day"] == (start + timedelta(days=1)).date()
        assert new_source_row["scope"] == "boards"
        assert new_source_row["cohort"] == "new_discovery_source"
        assert new_source_row["distinct_inputs"] == new_source_row["newly_uncached"] == 1

        sample = index_budget_evidence.crawl_sample(start, end)
        assert [(row["slot"], row["manual_overlap_sources"]) for row in sample if row["manual_overlap_sources"]] == [
            (slot, 1),
        ]

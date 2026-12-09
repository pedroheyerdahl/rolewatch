from datetime import timedelta

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from rolewatch import description_facts, index_budget_evidence


def test_demand_counts_distinct_title_description_inputs_across_scopes(rollback_database, monkeypatch):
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

        def reads(source_id, scope, at, postings, *, written=None):
            run = conn.execute("""
                INSERT INTO rolewatch_index.crawl_runs (slot,state,scope)
                VALUES (%s,'complete',%s) RETURNING id
            """, (at, scope)).fetchone()["id"]
            conn.execute("""
                INSERT INTO rolewatch_index.crawl_steps (run_id,source_id,state,seen,finished_at)
                VALUES (%s,%s,'complete',%s,%s)
            """, (run, source_id, len(postings), written or at))
            for posting in postings:
                opening = conn.execute("""
                    INSERT INTO rolewatch_index.openings (identity_keys,title,employer,current_version)
                    VALUES ('{}',%s,'Example','1') RETURNING id
                """, (posting["title"],)).fetchone()["id"]
                conn.execute("""
                    INSERT INTO rolewatch_index.posting_versions (opening_id,version,posting,source_id,seen_at)
                    VALUES (%s,'1',%s,%s,%s)
                """, (opening, Jsonb(posting), source_id, written or at))

        workday = source("workday", "workspace", start - timedelta(days=2))
        boards = source("ashby", "discovery", start)
        reads(workday, "workday", start - timedelta(days=1), [unchanged])
        reads(workday, "workday", start + timedelta(hours=5), [unchanged | {"metadata": True}, recurring, cached])
        reads(boards, "boards", start + timedelta(days=1, hours=17), [recurring, discovered], written=end)
        conn.execute("""
            INSERT INTO rolewatch_index.saved_facts (step_digest,read_digest,facts,saved_at)
            VALUES (%s,%s,'{}',%s)
        """, (step, description_facts.read_key(cached), start))

        rows = index_budget_evidence.demand(step, start, end)
        recurring_row, new_source_row = rows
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

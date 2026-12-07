def test_replay_selects_the_latest_retained_screening_before_each_decision(conn):
    from uuid import uuid4
    from psycopg.types.json import Jsonb
    from rolewatch.evals.targets.screening import REPLAY_ROWS

    old_run, new_run, link_run = uuid4(), uuid4(), uuid4()
    conn.execute("""INSERT INTO runs(id,kind,created_at)
                    VALUES (%s,'search','2025-01-01'),(%s,'search','2025-03-01'),(%s,'links','2025-01-15')""",
                 (old_run, new_run, link_run))
    posting = {'description': 'Real evidence', 'location_scope': 'unknown', 'url': 'https://example.com/job', 'company': 'Acme'}
    suffix = uuid4().hex
    jobs = [(f'consider-{suffix}', 'Rejected'), (f'skip-{suffix}', 'Decided not to apply'),
            (f'import-{suffix}', 'Interviewing'), (f'undecided-{suffix}', 'Not applied yet')]
    for job, status in jobs:
        conn.execute("INSERT INTO jobs(id,title,company,url,current_version,posting,status) VALUES (%s,'Job','Acme','',%s,%s,%s)",
                     (job, f'{job}-new', Jsonb(posting), status))
    for job, outcome in [(jobs[0][0], 'excluded'), (jobs[1][0], 'strong')]:
        conn.execute("INSERT INTO application_events(job_id,status,recorded_at) VALUES (%s,%s,'2025-02-01')",
                     (job, 'Submitted' if job == jobs[0][0] else 'Decided not to apply'))
        for run, version, current_outcome in [(old_run, f'{job}-old', outcome), (new_run, f'{job}-new', 'plausible'), (link_run, f'{job}-link', 'plausible')]:
            conn.execute("INSERT INTO assessments(version,job_id,run_id,input,state,result) VALUES (%s,%s,%s,%s,'complete',%s)",
                         (version, job, run, Jsonb({'posting': posting, 'profile': {}, 'mode': 'model'}),
                          Jsonb({'outcome': current_outcome})))
    retired_run = uuid4()
    conn.execute("INSERT INTO runs(id,kind,created_at) VALUES (%s,'search','2025-01-20')", (retired_run,))
    conn.execute("""INSERT INTO assessments(version,job_id,run_id,state,input,result)
                    VALUES (%s,%s,%s,'superseded',NULL,'{"outcome":"needs_review"}')""",
                 (f'{jobs[0][0]}-retired', jobs[0][0], retired_run))
    assert {row['version']: (row['label'], row['stratum']) for row in conn.execute(REPLAY_ROWS)} == {
        f'{jobs[0][0]}-old': ('consider', 'excluded'),
        f'{jobs[1][0]}-old': ('skip', 'inbox'),
    }


def test_replay_uses_the_screened_posting_after_a_board_refresh(conn, monkeypatch, capsys):
    import json
    from contextlib import nullcontext
    from contextvars import Context
    from io import StringIO

    from psycopg.types.json import Jsonb
    from rolewatch import graph, store
    from rolewatch.evals import __main__ as cli
    from rolewatch.evals.targets import screening
    from rolewatch.collector import _normalize
    from tests.search_fixtures import POSTING

    profile = {"facts": [{"id": "agents", "text": "Built agents."}], "languages": []}
    board = {"kind": "ashby", "name": POSTING["company"], "url": "https://api.ashbyhq.com/posting-api/job-board/fixture"}
    raw = {**POSTING["raw"], "title": POSTING["title"], "jobUrl": POSTING["url"],
           "descriptionPlain": POSTING["description"]}
    posting = _normalize(board, raw)
    assert store.version_posting(conn, posting, profile, store.enqueue_run(conn, "live"))
    job_id = store.posting_id(posting)
    saved = {"outcome": "strong", "evidence": [{"quote": POSTING["description"], "fact_ids": ["agents"]}]}
    conn.execute("UPDATE assessments SET state='complete',result=%s WHERE job_id=%s",
                 (Jsonb({**saved, "profile_facts": profile["facts"]}), job_id))
    store.record_status(conn, job_id, "Submitted")
    changed = _normalize(board, {**raw, "descriptionPlain": "Build a different platform."})
    assert not store.version_posting(conn, changed, profile, store.enqueue_run(conn, "live"))
    current = conn.execute("SELECT posting->>'description' AS description FROM jobs WHERE id=%s", (job_id,)).fetchone()
    assert current["description"] == "Build a different platform."

    seen = []
    workspace = store.current_workspace_id()

    def evaluate(state):
        seen.append((store.current_workspace_id(), state["input"]["posting"]["description"]))
        if len(seen) > 1:
            raise TimeoutError("private provider detail")
        print("synthetic telemetry")
        return {"assessment": graph.result("needs_review", "Relevant experience is unclear.")}

    monkeypatch.setenv("OPENAI_API_KEY", "stub")
    monkeypatch.setattr(graph, "evaluate", evaluate)
    monkeypatch.setattr(screening, "db", lambda: nullcontext(conn))
    monkeypatch.setattr("sys.argv", ["evals", "screening"])
    Context().run(cli.main)
    baseline = capsys.readouterr()
    item, = json.loads(baseline.out)["items"]
    assert "synthetic telemetry" in baseline.err
    assert item["original_result"] == saved
    assert item["current"] == "needs_review"

    added = {**posting, "key": "fixture:new-decision", "url": "https://example.test/new-decision"}
    assert store.version_posting(conn, added, profile, store.enqueue_run(conn, "live"))
    added_id = store.posting_id(added)
    conn.execute("UPDATE assessments SET state='complete',result=%s WHERE job_id=%s", (Jsonb(saved), added_id))
    store.record_status(conn, added_id, "Submitted")
    monkeypatch.setattr("sys.argv", ["evals", "screening", "--baseline", "-"])
    monkeypatch.setattr("sys.stdin", StringIO(baseline.out))
    Context().run(cli.main)

    candidate = json.loads(capsys.readouterr().out)
    assert seen == [(workspace, POSTING["description"])] * 2
    assert candidate["comparison"]["summary"]["by_status"] == {"candidate_unavailable": 1, "baseline_missing": 1}
    pair = next(row for row in candidate["comparison"]["items"] if row["version"] == item["version"])
    assert (pair["baseline_outcome"], pair["candidate_outcome"]) == ("needs_review", "unavailable")
    failed, = [row for row in candidate["items"] if row["version"] == item["version"]]
    assert (failed["current"], failed["error"]) == ("unavailable", "timeout")
    assert failed["elapsed_ms"] >= 0
    skipped, = [row for row in candidate["items"] if row["version"] != item["version"]]
    assert skipped["status"] == "not_run"

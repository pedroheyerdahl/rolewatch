def test_replay_selects_the_latest_screening_before_each_decision(conn):
    from uuid import uuid4
    from psycopg.types.json import Jsonb
    from rolewatch.matcher_replay import REPLAY_ROWS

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
    assert {row['version']: (row['label'], row['stratum']) for row in conn.execute(REPLAY_ROWS)} == {
        f'{jobs[0][0]}-old': ('consider', 'excluded'),
        f'{jobs[1][0]}-old': ('skip', 'inbox'),
    }


def test_replay_uses_the_screened_posting_after_a_board_refresh(conn, monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from psycopg.types.json import Jsonb
    from rolewatch import graph, matcher_replay, store
    from rolewatch.collector import _normalize
    from tests.search_fixtures import POSTING

    profile = {"facts": [], "languages": []}
    board = {"kind": "ashby", "name": POSTING["company"], "url": "https://api.ashbyhq.com/posting-api/job-board/fixture"}
    raw = {**POSTING["raw"], "title": POSTING["title"], "jobUrl": POSTING["url"],
           "descriptionPlain": POSTING["description"]}
    posting = _normalize(board, raw)
    assert store.version_posting(conn, posting, profile, store.enqueue_run(conn, "live"))
    job_id = store.posting_id(posting)
    conn.execute("UPDATE assessments SET state='complete',result=%s WHERE job_id=%s",
                 (Jsonb({"outcome": "strong"}), job_id))
    store.record_status(conn, job_id, "Submitted")
    changed = _normalize(board, {**raw, "descriptionPlain": "Build a different platform."})
    assert not store.version_posting(conn, changed, profile, store.enqueue_run(conn, "live"))
    current = conn.execute("SELECT posting->>'description' AS description FROM jobs WHERE id=%s", (job_id,)).fetchone()
    assert current["description"] == "Build a different platform."

    seen = []
    def invoke(state, _config):
        seen.append(state["input"]["posting"]["description"])
        return {"result": {"outcome": "strong"}}

    monkeypatch.setenv("OPENAI_API_KEY", "stub")
    monkeypatch.setattr(graph, "build_graph", lambda _saver: SimpleNamespace(invoke=invoke))
    monkeypatch.setattr(matcher_replay, "db", lambda: nullcontext(conn))
    monkeypatch.setattr("sys.argv", ["matcher_replay"])
    matcher_replay.main()
    assert seen == [POSTING["description"]]

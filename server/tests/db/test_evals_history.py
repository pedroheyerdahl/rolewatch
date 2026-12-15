from datetime import UTC

from tests.search_fixtures import job_posting, stored_input, stored_job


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
        conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting,description_digest,status)
                        VALUES (%s,'Job','Acme','',%s,%s,%s,%s)""", (job, f'{job}-new', *stored_job(conn, posting), status))
    for job, outcome in [(jobs[0][0], 'excluded'), (jobs[1][0], 'strong')]:
        conn.execute("INSERT INTO application_events(job_id,status,recorded_at) VALUES (%s,%s,'2025-02-01')",
                     (job, 'Submitted' if job == jobs[0][0] else 'Decided not to apply'))
        for run, version, current_outcome in [(old_run, f'{job}-old', outcome), (new_run, f'{job}-new', 'plausible'), (link_run, f'{job}-link', 'plausible')]:
            conn.execute("""INSERT INTO assessments(version,job_id,run_id,input,description_digest,state,result)
                            VALUES (%s,%s,%s,%s,%s,'complete',%s)""",
                         (version, job, run, *stored_input(conn, {'posting': posting, 'profile': {}, 'mode': 'model'}),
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


def test_replay_uses_the_screened_posting_after_a_board_refresh(conn, monkeypatch, capsys, tmp_path):
    import json
    from contextlib import nullcontext
    from contextvars import Context

    from psycopg.types.json import Jsonb
    from rolewatch import description_facts, graph, store
    from rolewatch.evals import __main__ as cli, recordings
    from rolewatch.posting_facts import PostingFacts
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
    assert job_posting(conn, job_id)["description"] == "Build a different platform."

    seen = []
    workspace = store.current_workspace_id()

    def assess_fit(envelope, _facts):
        seen.append((store.current_workspace_id(), envelope["posting"]["description"]))
        if len(seen) > 1:
            raise TimeoutError("private provider detail")
        print("synthetic telemetry")
        return graph.result("needs_review", "Relevant experience is unclear."), None, 0

    monkeypatch.setenv("OPENAI_API_KEY", "stub")
    monkeypatch.setattr(description_facts, "extract", lambda _posting, _step: (PostingFacts(), {}))
    monkeypatch.setattr(graph, "assess_fit", assess_fit)
    monkeypatch.setattr(graph, "assess_preference", lambda _envelope: (50, 0))
    monkeypatch.setattr(screening, "db", lambda **kwargs: nullcontext(conn))
    monkeypatch.setattr(recordings, "PRIVATE_EVALS", tmp_path)
    run = ["evals", "screening", "--max-usd", "1"]
    baseline_path, candidate_path = tmp_path / "baseline.json", tmp_path / "candidate.json"
    monkeypatch.setattr("sys.argv", [*run, "--out", str(baseline_path)])
    Context().run(cli.main)
    assert "synthetic telemetry" in capsys.readouterr().err
    item, = json.loads(baseline_path.read_text())["items"]
    assert item["original_result"] == saved
    assert item["current"] == "needs_review"

    added = {**posting, "key": "fixture:new-decision", "url": "https://example.test/new-decision"}
    assert store.version_posting(conn, added, profile, store.enqueue_run(conn, "live"))
    added_id = store.posting_id(added)
    conn.execute("UPDATE assessments SET state='complete',result=%s WHERE job_id=%s", (Jsonb(saved), added_id))
    store.record_status(conn, added_id, "Submitted")
    monkeypatch.setattr("sys.argv", [*run, "--baseline", str(baseline_path), "--out", str(candidate_path)])
    Context().run(cli.main)

    candidate = json.loads(candidate_path.read_text())
    assert seen == [(workspace, POSTING["description"])] * 2
    assert candidate["comparison"]["summary"]["by_status"] == {"candidate_unavailable": 1, "baseline_missing": 1}
    pair = next(row for row in candidate["comparison"]["items"] if row["version"] == item["version"])
    assert (pair["baseline_outcome"], pair["candidate_outcome"]) == ("needs_review", "unavailable")
    failed, = [row for row in candidate["items"] if row["version"] == item["version"]]
    assert (failed["current"], failed["error"]) == ("unavailable", "timeout")
    assert failed["elapsed_ms"] >= 0
    skipped, = [row for row in candidate["items"] if row["version"] != item["version"]]
    assert skipped["status"] == "not_run"


def test_build_freezes_traffic_and_caps_only_replayable_quality_cases(conn, monkeypatch, tmp_path, capsys):
    import json
    from contextlib import nullcontext
    from datetime import datetime
    from uuid import uuid4

    import pytest
    from psycopg.types.json import Jsonb
    from rolewatch import screening_runs, store
    from rolewatch.queues import PROFILE_DIGEST
    from rolewatch.evals import recordings
    from rolewatch.evals.targets import screening

    window_end = datetime(2025, 3, 1, tzinfo=UTC)
    old, first, later, rescreen, cancelled = [uuid4() for _ in range(5)]
    conn.execute("""INSERT INTO runs(id,kind,created_at,state)
                 VALUES (%s,'search','2025-01-01','partial'),(%s,'search','2025-02-01','complete'),
                        (%s,'live','2025-02-02','complete'),(%s,'rescreen','2025-02-02','complete'),
                        (%s,'search','2025-01-01','running')""",
                 (old, first, later, rescreen, cancelled))

    def event(job, version, run, *, employer="Busy", description=None, retired=False, failed=False, queued=False, url=None):
        posting = {"key": f"web:{job}", "url": url or f"https://example.test/{job}",
                   "application_url": "https://example.com/apply", "title": "Engineer",
                   "company": employer, "description": description or job}
        envelope = {"posting": posting, "profile": {"facts": []}, "policy": "historical"}
        conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting,description_digest)
                        VALUES (%s,'Engineer',%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                     (job, employer, posting["url"], version, *stored_job(conn, posting)))
        state = "queued" if queued else "error" if failed else "superseded" if retired else "complete"
        result = {"outcome": "excluded"}
        if not retired:
            result["model_calls"] = 0
        result = None if failed or queued else Jsonb(result)
        profile_digest = PROFILE_DIGEST.format("%(profile)s::jsonb")
        conn.execute(f"""INSERT INTO screening_profiles(digest,profile) VALUES ({profile_digest},%(profile)s)
                         ON CONFLICT DO NOTHING""", {"profile": Jsonb(envelope["profile"])})
        saved, text = stored_input(conn, {key: value for key, value in envelope.items() if key != "profile"})
        conn.execute(f"""INSERT INTO assessments(version,job_id,run_id,state,input,description_digest,result,attempts)
                         VALUES (%(version)s,%(job)s,%(run)s,%(state)s,
                                 CASE WHEN %(retired)s THEN NULL
                                      ELSE %(input)s::jsonb || jsonb_build_object('profile_digest',{profile_digest}) END,
                                 CASE WHEN NOT %(retired)s THEN %(text)s::bytea END,%(result)s,%(attempts)s)""",
                     {"version": version, "job": job, "run": run, "state": state, "retired": retired,
                      "input": saved, "text": text,
                      "profile": Jsonb(envelope["profile"]), "result": result, "attempts": int(not queued)})
        return envelope

    shared_description = "Shared job description"
    inputs = {f"busy-{i}": event(f"busy-{i}", f"busy-{i}", first) for i in range(8)}
    event("busy-0", "busy-repeat", later)
    event("old", "old-first", old)
    event("old", "outside-window-repeat", first)
    event("rescreen-only", "rescreen-only", rescreen)
    event("retired", "retired", first, retired=True)
    event("shared-a", "shared-a", first, employer="A", description=shared_description)
    event("shared-b", "shared-b", first, employer="B", description=shared_description)
    event("failed", "failed", first, employer="Failed", failed=True)
    event("failed", "successful-retry", later, employer="Failed")
    retried = event("requeued", "requeued", old, failed=True)
    store.record_run_posting(conn, old, "requeued", "new")
    assert store.queue_assessment(conn, "requeued", "requeued", later, retried)
    store.record_run_posting(conn, later, "requeued", "updated")
    conn.execute("""UPDATE assessments SET state='complete',result='{"outcome":"excluded"}'
                    WHERE version='requeued'""")
    unclaimed = event("first-after-cancel", "first-after-cancel", cancelled, employer="Cancelled", queued=True)
    store.record_run_posting(conn, cancelled, "first-after-cancel", "new")
    screening_runs.cancel_run(conn, cancelled)
    assert store.queue_assessment(conn, "first-after-cancel", "first-after-cancel", later, unclaimed)
    store.record_run_posting(conn, later, "first-after-cancel", "updated")
    conn.execute("""UPDATE assessments SET state='complete',result='{"outcome":"excluded","model_calls":0}'
                    WHERE version='first-after-cancel'""")
    store.record_run_posting(conn, first, "shared-a", "new")
    reviewed = event("reviewed", "reviewed", first, url="https://example.com/jobs?gh_jid=101")
    event("unreviewed", "unreviewed", first, url="https://example.com/jobs?gh_jid=102")
    reviewed_file = tmp_path / "reviewed.json"
    reviewed_file.write_text(json.dumps([{"version": "reviewed", "input": reviewed}]))
    store.record_status(conn, "busy-0", "Decided not to apply")
    conn.execute("UPDATE application_events SET recorded_at='2025-02-03' WHERE job_id='busy-0'")
    conn.execute("""INSERT INTO decision_feedback(job_id,version,action,source,reason,evidence,created_at)
                    VALUES ('busy-0','busy-0','skip','user','schedule','[]','2025-02-03')""")

    monkeypatch.setattr(screening, "replay_workspace_id", lambda workspace: workspace or store.current_workspace_id())
    monkeypatch.setattr(screening, "db", lambda **kwargs: nullcontext(conn))
    private = tmp_path / "data/evals"
    private.mkdir(parents=True)
    monkeypatch.setattr(recordings, "PRIVATE_EVALS", private)
    shared = tmp_path / "shared"
    shared.mkdir()
    linked = private / "linked"
    linked.symlink_to(shared, target_is_directory=True)
    for blocked_path in (shared, linked):
        with pytest.raises(SystemExit, match="2"):
            screening.main(["--build", str(blocked_path), "--reviewed", str(reviewed_file)])
        assert "data/evals/" in capsys.readouterr().err
        assert not (shared / "sample.json").exists()
    missing_archive_output = private / "missing-archive"
    assert screening.main(["--build", str(missing_archive_output), "--window-end", window_end.isoformat()]) == 0
    assert json.loads((missing_archive_output / "sample.json").read_text())["prior_review_cases"] == 0
    capsys.readouterr()
    outputs = [private / "one", private / "two"]
    for output in outputs:
        assert screening.main(["--build", str(output), "--size", "20", "--seed", "1",
                         "--window-end", window_end.isoformat(), "--reviewed", str(reviewed_file)]) == 0
    files = [output / "sample.json" for output in outputs]
    assert files[0].read_bytes() == files[1].read_bytes()
    assert json.JSONDecoder().raw_decode(capsys.readouterr().out)[0]["quality"]["cases"] == 6
    with pytest.raises(SystemExit, match="2"):
        screening.main(["--build", str(outputs[0]), "--size", "1", "--seed", "1",
                        "--window-end", window_end.isoformat(), "--reviewed", str(reviewed_file)])
    assert "already exists" in capsys.readouterr().err
    assert files[0].read_bytes() == files[1].read_bytes()
    data = json.loads(files[0].read_text())
    traffic = {case["id"]: case for case in data["cases"]}
    assert set(traffic) == inputs.keys() | {"retired", "shared-a", "shared-b", "failed", "unreviewed", "first-after-cancel"}
    assert sum(c["quality"] for c in traffic.values() if c["employer"] == "busy") == 3
    assert traffic["busy-0"]["input"] == inputs["busy-0"]
    assert traffic["busy-0"]["user_decision"]["reason"] == "schedule"
    assert traffic["retired"]["input"] is None and not traffic["retired"]["quality"]
    assert data["counts"]["traffic"]["missing_inputs"] == 1
    assert data["counts"]["reviewed_families"]["cases"] == 1
    assert data["counts"]["rechecks"]["cases"] == 4
    assert data["counts"]["earlier_queue"]["cases"] == 1
    assert traffic["first-after-cancel"]["quality"]
    assert data["counts"]["traffic"]["by_outcome"]["failed"] == 1
    assert data["counts"]["traffic"]["by_route"] == {"unknown": 2, "no_model_call": len(traffic) - 2}
    assert traffic["failed"]["result"] is None and traffic["failed"]["replayable"]


def test_decision_set_reads_the_latest_skip_of_a_job(conn):
    from psycopg.types.json import Jsonb
    from rolewatch import store
    from rolewatch.evals import decision_set

    conn.execute("INSERT INTO jobs(id,title,company,url,current_version,posting,status) "
                 "VALUES ('reskipped','Job','Acme','','v',%s,'Decided not to apply')", (Jsonb({}),))
    for reason in ("country-restriction", "country-restriction"):
        conn.execute("""INSERT INTO decision_feedback(job_id,version,action,source,reason,evidence)
                        VALUES ('reskipped','v','skip','user',%s,'[]')""", (reason,))
    latest = conn.execute("SELECT max(id) FROM decision_feedback WHERE job_id='reskipped'").fetchone()["max"]
    query = decision_set.REASONS.replace("%(workspace)s", f"'{store.current_workspace_id()}'")
    assert [row["decision"] for row in conn.execute(query) if row["id"] == "reskipped"] == [latest]


def test_decision_set_reads_decided_jobs_and_borrows_text_the_index_holds(conn, monkeypatch):
    import base64
    from psycopg.types.json import Jsonb
    from rolewatch import index_text, store
    from rolewatch.evals import decision_set

    # The build reads production as a role that sees every workspace and the job index.
    conn.execute("RESET ROLE")

    def job(job_id, status, description, keys=(), restore=None):
        conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting,description_digest,status,
                                         identity_keys,restore_override)
                        VALUES (%s,'Job','Acme','','v',%s,%s,%s,%s,%s)""",
                     (job_id, *stored_job(conn, {"description": description}), status, list(keys),
                      restore and Jsonb(restore)))

    job("applied", "Submitted", "Build pipelines.")
    job("stage-unknown", "Stage unknown", "Build pipelines.")
    job("restored", "Not applied yet", "Build pipelines.", restore={"restored_from": "skipped"})
    job("waiting", "Not applied yet", "Build pipelines.")
    job("tracked", "Decided not to apply", "", keys=["url:acme.example/1"])
    source = conn.execute("""INSERT INTO rolewatch_index.sources (kind,url,employer,origin)
                             VALUES ('greenhouse','https://acme.example/jobs','Acme','workspace') RETURNING id""").fetchone()["id"]
    opening = conn.execute("""INSERT INTO rolewatch_index.openings (identity_keys,title,current_version)
                              VALUES ('{url:acme.example/1}','Job','1') RETURNING id""").fetchone()["id"]
    conn.execute("""INSERT INTO rolewatch_index.posting_versions
                        (opening_id,version,posting,description_digest,source_id,seen_at,embedding_key,read_digest)
                    VALUES (%s,'1','{}',%s,%s,now(),'','')""", (opening, *index_text.save(conn, ["Indexed text."]), source))

    def rows(query):
        return conn.execute(query.replace("%(workspace)s", f"'{store.current_workspace_id()}'")).fetchall()

    monkeypatch.setattr(decision_set, "prod_rows", lambda query, _workspace: rows(query))
    assert [(job["id"], job["posting"]) for job in decision_set.decided_jobs(None)] == [
        ("applied", {"description": "Build pipelines."}), ("restored", {"description": "Build pipelines."}),
        ("stage-unknown", {"description": "Build pipelines."}), ("tracked", {"description": ""})]
    assert {row["id"]: row["scope"] for row in rows(decision_set.SCOPES)} == dict.fromkeys(
        ("applied", "restored", "stage-unknown", "tracked"), "unknown")
    assert [(row["id"], index_text.decode(conn, base64.b64decode(row["description"])))
            for row in rows(decision_set.INDEXED)] == [("tracked", "Indexed text.")]
    assert len(rows(decision_set.PROFILE)) == 1

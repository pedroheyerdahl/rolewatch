from contextvars import copy_context
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from threading import Event
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tests.search_fixtures import claim_test_assessments, expire_claims, process_next

from rolewatch import api, description_facts, graph, screening_runs, worker
from rolewatch.posting_facts import PostingFacts
from rolewatch.queues import SCREENING_INPUT
from rolewatch.criteria import SearchCriteria

TEXT = """Skills
• Rust, robotics and machine learning benchmarks
Work History
Staff Engineer | Example Company
• Built production retrieval services and
  shipped a hybrid search API.
• Led evaluation for deployed agent workflows.
Education
• Completed a technical course at Example University.
Languages
English (C1) – fluent, Spanish
"""
EVIDENCE = [
    "Built production retrieval services and shipped a hybrid search API.",
    "Led evaluation for deployed agent workflows.",
]


@pytest.fixture
def resume_model(monkeypatch):
    from types import SimpleNamespace

    from rolewatch import resume

    def suggest(messages, **_config):
        if messages[-1][1] != TEXT:
            return {"skills": ["Python", "SQL"]}
        return {
            "languages": ["English (C1) – fluent", "Spanish"],
            "work_history": [{"title": "Staff Engineer", "company": "Example Company", "responsibilities": [
                {"source": EVIDENCE[0], "rewrite": "Shipped a hybrid search API with production retrieval services."},
                {"source": EVIDENCE[1], "rewrite": "Evaluated deployed agent workflows."},
            ]}],
        }

    monkeypatch.setattr(resume, "structured_model", lambda *_a, **_kw: SimpleNamespace(invoke=suggest))


def test_retired_employer_exclusion_is_rejected(api_client):
    settings = {"residence": "BR", "salary_minimum": 90000, "skills": ["Build data platforms"]}
    assert api_client.put("/api/criteria", json=settings).status_code == 200
    response = api_client.put("/api/criteria", json={
        **settings, "employer_location_mode": "exclude", "employer_locations": ["BR"],
    })
    assert response.status_code == 422
    assert api_client.get("/api/criteria").json()["employer_locations"] == []


def test_unblocking_a_name_keeps_another_block_the_registry_names_the_same(conn, api_client):
    from rolewatch import store

    with store.db(control=True) as control:
        control.execute("INSERT INTO rolewatch_index.employers(key,name,quality) VALUES ('acmeholdings','Acme',2)")
    for name in ("Acme Holdings", "Acme"):
        assert api_client.put("/api/companies/block", json={"name": name, "blocked": True}).status_code == 200
    assert api_client.put("/api/companies/block", json={"name": "acme", "blocked": False}).status_code == 200
    assert conn.execute("SELECT key,label FROM employer_exclusions ORDER BY key").fetchall() == [
        {"key": "acmeholdings", "label": "Acme Holdings"}]


@pytest.mark.parametrize("supported_board", [True, False], ids=["board", "name"])
def test_cover_company_from_job(conn, api_client, supported_board):
    from rolewatch import store
    from tests.search_fixtures import POSTING

    assert api_client.put("/api/criteria", json={"residence": "BR", "salary_minimum": 90000,
                                                "skills": ["Build data platforms"]}).status_code == 200
    assert api_client.put("/api/companies/cover", json={"name": " Existing ", "covered": True}).status_code == 200
    url = POSTING["url"] if supported_board else "https://fixture.example/jobs/engineer"
    posting = {**POSTING, "url": url}
    assert store.version_posting(conn, posting, store.profile_data(conn), store.enqueue_run(conn, "live"))
    job_id = store.posting_id(posting)
    store.record_status(conn, job_id, "Decided not to apply")
    path = f"/api/jobs/{job_id}/cover-company"
    company = {"name": posting["company"]}
    assert api_client.put("/api/companies/block", json={**company, "blocked": True}).status_code == 200
    blocked = api_client.post(path)
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["detail"] == "Remove this company from Companies to avoid before covering it."
    manual = api_client.put("/api/companies/cover", json={**company, "url": url, "covered": True})
    assert (manual.status_code, manual.json()) == (409, blocked.json())
    existing = {"key": "existing", "name": "Existing", "state": "looking", "open_jobs": 0, "inbox_jobs": 0}
    assert api_client.get("/api/companies").json() == {"cover": [existing], "blocked": ["Fixture"]}

    assert api_client.put("/api/companies/block", json={**company, "blocked": False}).status_code == 200
    # The registry signed the job under a key its display name does not derive, and a named company keeps that key.
    conn.execute("UPDATE jobs SET employer_key='fixturegroup' WHERE id=%s", (job_id,))
    if supported_board:
        # A company typed earlier by this name gives its slot back once the job's board covers it.
        assert api_client.put("/api/companies/cover", json={**company, "covered": True}).status_code == 200
    for _ in range(2):
        response = api_client.post(path)
        assert response.status_code == 200, response.text
    indexed = conn.execute("SELECT url FROM rolewatch_index.sources").fetchall()
    assert conn.execute("SELECT key FROM covered_companies WHERE key<>'existing'").fetchall() == (
        [] if supported_board else [{"key": "fixturegroup"}])
    assert conn.execute("SELECT current_user AS role").fetchone()["role"] == "rolewatch_workspace"
    # A board the index registered covers the company at once. A name waits for source discovery to find one.
    fixture = {"key": "fixture" if supported_board else "fixturegroup", "name": "Fixture", "state": "covered" if supported_board else "looking", "open_jobs": 0, "inbox_jobs": 0}
    assert api_client.get("/api/companies").json()["cover"] == [existing, fixture]
    assert indexed == ([{"url": "https://api.ashbyhq.com/posting-api/job-board/fixture"}] if supported_board else [])
    assert api_client.get("/api/criteria").json()["skills"] == ["Build data platforms"]
    # Giving its board replaces the entry the list showed, by its key, however the name is spelled.
    entry = {"key": fixture["key"], "name": "fixture"}
    board = api_client.put("/api/companies/cover", json={**entry, "url": POSTING["url"], "covered": True})
    assert board.status_code == 200, board.text
    assert [row["name"] for row in api_client.get("/api/companies").json()["cover"]] == ["Existing", "fixture"]
    entry["key"] = api_client.get("/api/companies").json()["cover"][1]["key"]
    assert api_client.put("/api/companies/cover", json={**entry, "covered": False}).status_code == 200
    assert [row["name"] for row in api_client.get("/api/companies").json()["cover"]] == ["Existing"]

    # Discovery looked for the named company and found no source it can read, so the list asks for its careers page.
    conn.execute("SET LOCAL ROLE NONE")
    conn.execute("""INSERT INTO rolewatch_index.discovery_employers (employer_key,employer,evidence,retry_at)
                    VALUES ('existing','Existing','',now()+interval '1 day')""")
    conn.execute("SET LOCAL ROLE rolewatch_workspace")
    assert api_client.get("/api/companies").json()["cover"][0]["state"] == "not_found"

    # Once an active source lists jobs under the company's employer key, the index covers it.
    conn.execute("SET LOCAL ROLE NONE")
    conn.execute("""
        WITH source AS (INSERT INTO rolewatch_index.sources (kind,url,employer,origin)
                        VALUES ('lever','https://api.lever.co/v0/postings/existing','Existing Inc.','discovery') RETURNING id),
             opening AS (INSERT INTO rolewatch_index.openings (identity_keys,title,current_version,employer_key)
                         VALUES ('{}','Engineer','v1','existing') RETURNING id)
        INSERT INTO rolewatch_index.posting_presence (source_id,posting_key,opening_id,version,last_seen,present)
        SELECT source.id,'lever:existing:1',opening.id,'v1',now(),true FROM source, opening""")
    conn.execute("SET LOCAL ROLE rolewatch_workspace")
    assert api_client.get("/api/companies").json()["cover"][0] == {**existing, "state": "covered", "open_jobs": 1}


def test_named_companies_are_limited_but_boards_and_removal_are_not(api_client, conn):
    named = [f"Company {i}" for i in range(25)]
    for name in named:
        assert api_client.put("/api/companies/cover", json={"name": name, "covered": True}).status_code == 200
    over = api_client.put("/api/companies/cover", json={"name": "Company 26", "covered": True})
    assert over.status_code == 422
    # A name without letters or digits has no employer key to look up.
    blank = api_client.put("/api/companies/cover", json={"name": "---", "covered": True})
    assert (blank.status_code, blank.json()["detail"]) == (422, "Enter the company name.")
    # A typed name has a length limit. A longer one covered from a job keeps its name, and its entry can still change.
    long_name = {"name": "x" * 121, "covered": True}
    assert api_client.put("/api/companies/cover", json=long_name).status_code == 422
    # A key names an entry the list shows, never a new one.
    assert api_client.put("/api/companies/cover", json={**long_name, "key": "unlisted"}).status_code == 404
    conn.execute("UPDATE covered_companies SET name=%s WHERE key='company3'", (long_name["name"],))
    entry = {**long_name, "key": "company3"}
    assert api_client.put("/api/companies/cover", json={**entry, "url": "https://jobs.lever.co/x"}).status_code == 200
    [entry["key"]] = [row["key"] for row in api_client.get("/api/companies").json()["cover"] if row["name"] == entry["name"]]
    assert api_client.put("/api/companies/cover", json={**entry, "covered": False}).status_code == 200
    assert entry["name"] not in {row["name"] for row in api_client.get("/api/companies").json()["cover"]}
    assert api_client.put("/api/companies/cover", json={"name": "Company 3", "covered": True}).status_code == 200
    # Naming a company again, or giving a board for a named one, needs no room.
    again = api_client.put("/api/companies/cover", json={"name": "company 3", "covered": True})
    assert again.status_code == 200, again.text
    board = {"name": "Company 0", "url": "https://jobs.lever.co/company-0", "covered": True}
    assert api_client.put("/api/companies/cover", json=board).status_code == 200
    assert api_client.put("/api/companies/cover", json={
        "name": "Company 26", "url": "https://jobs.lever.co/company-26", "covered": True}).status_code == 200
    covered = api_client.get("/api/companies").json()["cover"]
    assert len(covered) == 26 and {company["name"] for company in covered} >= {"Company 0", "Company 26"}
    # Greenhouse ignores case, so the index keeps the board under the spelling it registered first, and the board the
    # workspace gave in another case is still covered by it.
    conn.execute("SET LOCAL ROLE NONE")
    conn.execute("""INSERT INTO rolewatch_index.sources (kind,url,employer,origin)
                    VALUES ('greenhouse','https://boards-api.greenhouse.io/v1/boards/casey/jobs','casey','harvest')""")
    conn.execute("SET LOCAL ROLE rolewatch_workspace")
    cased = {"name": "Company 0", "url": "https://job-boards.greenhouse.io/Casey", "covered": True}
    assert api_client.put("/api/companies/cover", json=cased).status_code == 200
    assert {company["name"]: company["state"] for company in api_client.get("/api/companies").json()["cover"]}[
        "Company 0"] == "covered"
    assert conn.execute("SELECT count(*) AS named FROM covered_companies").fetchone()["named"] == 24

    assert api_client.put("/api/companies/cover", json={"name": "COMPANY 0", "covered": False}).status_code == 200
    assert conn.execute("SELECT name FROM sources WHERE watched").fetchall() == [{"name": "Company 26"}]
    assert api_client.put("/api/companies/cover", json={"name": "Company 1", "covered": False}).status_code == 200
    assert conn.execute("SELECT count(*) AS named FROM covered_companies").fetchone()["named"] == 23


def test_pay_settings_accept_large_local_currency_amounts_and_ignore_old_targets(api_client):
    payload = {"residence": "VN", "skills": ["Build software"], "pay_currency": "VND",
               "pay_period": "monthly", "salary_minimum": 180_000_000}
    response = api_client.put("/api/criteria", json={**payload, "salary_target": 100_000_000})
    assert response.status_code == 200
    saved = api_client.get("/api/criteria").json()
    assert "salary_target" not in response.json()
    assert "salary_target" not in saved
    assert {key: saved[key] for key in payload} == payload


def test_oversized_profile_is_rejected(api_client):
    # One account must not inflate the profile that travels with every screening call.
    huge = [{"id": f"manual-{i}", "text": f"{i:05d} " + "x" * 1990} for i in range(200)]
    response = api_client.put("/api/profile", json={"facts": huge, "languages": []})
    assert response.status_code == 413
    assert "too large" in response.json()["detail"]
    too_many = [{"id": f"manual-{i}", "text": "valid fact"} for i in range(401)]
    assert api_client.put("/api/profile", json={"facts": too_many, "languages": []}).status_code == 422


def test_api_keeps_criteria_and_experience_separate(saves_queue_no_search, conn, api_client, resume_model):
    from rolewatch import store
    from tests.search_fixtures import POSTING

    manual_languages = ["chinese – cantonese", "english - fluent"]
    assert api_client.put("/api/profile", json={"facts": [], "languages": manual_languages}).status_code == 200
    initial = api_client.get("/api/profile").json()
    assert "criteria" not in initial
    criteria = api_client.get("/api/criteria").json()
    criteria.update(titles=["AI Architect"], skills=["Knowledge graphs"], avoid=["Presales"],
                    residence="PT", salary_minimum=72000, employer_locations=["EUROPE", "CA"])
    assert api_client.put("/api/criteria", json=criteria).json() == criteria
    previous_run = store.enqueue_run(conn, "live")
    assert store.version_posting(conn, POSTING, store.profile_data(conn), previous_run)
    store.record_presence(conn, "profile-fixture", [store.posting_id(POSTING)])
    conn.execute("UPDATE runs SET state='complete' WHERE id=%s", (previous_run,))
    conn.execute("UPDATE assessments SET state='complete' WHERE run_id=%s", (previous_run,))
    response = api_client.post("/api/profile/resume/preview", content=TEXT,
                               headers={"Content-Type": "text/plain", "X-Resume-Name": "test-resume.txt"})
    assert response.status_code == 200, response.text
    drafted = response.json()
    assert drafted["unassigned_candidates"] == []
    assert drafted["languages"] == ["English", "Spanish"]
    role, = drafted["work_history"]
    assert role["responsibilities"] == [
        "Shipped a hybrid search API with production retrieval services.", "Evaluated deployed agent workflows.",
    ]
    assert api_client.get("/api/profile").json()["facts"] == initial["facts"]
    request = {key: drafted[key] for key in (
        "filename", "work_history", "work_source_quotes", "education", "certifications", "languages",
    )}
    request["candidates"] = drafted["unassigned_candidates"]
    response = api_client.put("/api/profile/resume", json=request)
    assert response.status_code == 200, response.text
    first = response.json()
    assert first["resume"]["filename"] == drafted["filename"]
    assert api_client.get("/api/profile").json()["languages"] == [*manual_languages, "spanish"]
    assert drafted["work_source_quotes"] == {role["id"]: EVIDENCE}
    assert {fact["text"] for fact in first["facts"]} == {
        "Work: Staff Engineer · Example Company", *role["responsibilities"],
    }
    saved = api_client.put("/api/profile", json={"facts": first["facts"], "languages": [" English", "english"]}).json()
    assert saved["languages"] == ["english"] and saved["resume"] == first["resume"]
    assert conn.execute("SELECT id FROM runs").fetchall() == [{"id": previous_run}]
    assert api_client.get("/api/criteria").json() == criteria
    assert api_client.put("/api/criteria", json={**criteria, "skills": []}).status_code == 422
    duplicate = {"facts": [first["facts"][0]] * 2, "languages": []}
    assert api_client.put("/api/profile", json=duplicate).status_code == 422
    credential = {"id": "cert-example", "name": "Cloud Architecture", "organization": "Example Institute"}
    qualified = api_client.put("/api/profile", json={**saved, "certifications": [credential]}).json()
    qualification, = [fact for fact in qualified["facts"] if fact["id"].startswith("credential-")]
    assert qualification["text"] == "Certification: Cloud Architecture · Example Institute"
    assert qualification in api_client.get("/api/profile").json()["facts"]
    assert api_client.put("/api/profile", json={**qualified, "certifications": []}).json()["facts"] == saved["facts"]


def test_resume_txt_and_docx_preview_uploads(api_client, resume_model):
    from io import BytesIO
    from zipfile import ZipFile
    data = BytesIO()
    with ZipFile(data, 'w') as doc:
        doc.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Python and SQL</w:t></w:r></w:p></w:body></w:document>')
    for content_type, body in [('text/plain', b'Python and SQL'), ('application/vnd.openxmlformats-officedocument.wordprocessingml.document', data.getvalue())]:
        response = api_client.post('/api/profile/resume/preview', content=body, headers={'Content-Type': content_type, 'X-Resume-Name': 'cv'})
        assert response.status_code == 200, response.text
        assert response.json()['skills'] == ['Python', 'SQL']


def test_correcting_work_history_does_not_restore_an_older_duplicate(conn, api_client):
    from rolewatch import store

    skill = {"id": "skill-snowflake", "text": "Skill: Snowflake"}
    duty = {"id": "resume-old", "text": "Built Snowflake pipelines."}
    old_skill = {"id": "manual-snowflake", "text": " snowflake "}
    note = {"id": "manual-unique", "text": "Volunteered at a food bank."}
    role = {"id": "example", "title": "Data Engineer", "company": "Example",
            "responsibilities": ["Built Snowflake pipelines."]}
    original = {"facts": [skill, duty, old_skill, note], "languages": [], "work_history": [role]}
    store.save_profile(conn, original)

    public = api_client.get("/api/profile").json()
    assert {f["id"] for f in public["facts"] if not f["id"].startswith("work-")} == {skill["id"], note["id"]}

    # A profile loaded before the duplicate cleanup may still send the old notes.
    revised = {**role, "responsibilities": ["Maintained internal reports."]}
    stale = api_client.put("/api/profile", json={**original, "work_history": [revised]})
    assert stale.status_code == 409, stale.text
    assert store.profile_data(conn)["work_history"] == [role]

    response = api_client.put("/api/profile", json={**public, "work_history": [revised]})
    assert response.status_code == 200, response.text
    saved = store.profile_data(conn)
    assert {f["text"] for f in saved["facts"]} == {
        skill["text"], note["text"], "Work: Data Engineer · Example", "Maintained internal reports.",
    }


def test_resume_dismissal_preserves_unreviewed_and_manual_skills(api_client):
    manual = {"id": "skill-manual-fixture", "text": "Skill: Rust"}
    assert api_client.put("/api/profile", json={"facts": [manual], "languages": []}).status_code == 200
    path = "/api/profile/resume"
    assert api_client.put(path, json={"skills": ["Python", "SQL"]}).status_code == 200

    response = api_client.put(path, json={"dismissed_skills": ["python", "rust"]})
    assert response.status_code == 200
    saved = api_client.get("/api/profile").json()
    assert {fact["text"] for fact in saved["facts"]} == {"Skill: Rust", "Skill: SQL"}

    # A renamed import keeps its ID and is dismissed by the name it now shows.
    renamed = [{**fact, "text": "Skill: Go"} if fact["text"] == "Skill: SQL" else fact for fact in saved["facts"]]
    assert api_client.put("/api/profile", json={"facts": renamed, "languages": []}).status_code == 200
    assert api_client.put(path, json={"dismissed_skills": ["go"]}).status_code == 200
    assert {fact["text"] for fact in api_client.get("/api/profile").json()["facts"]} == {"Skill: Rust"}


def test_resume_rejects_stale_draft_with_standalone_experience(api_client):
    before = api_client.get("/api/profile").json()
    response = api_client.put("/api/profile/resume", json={
        "candidates": [{"source": EVIDENCE[0], "text": EVIDENCE[0]}], "skills": ["Python"],
    })
    assert response.status_code == 422
    assert "autofill" in response.json()["detail"].lower()
    assert api_client.get("/api/profile").json() == before


def test_board_refresh_uses_profile_saved_during_fetch(conn, api_client, search_connections, monkeypatch):
    from rolewatch import store, worker
    from tests.search_fixtures import POSTING

    job_id = store.posting_id(POSTING)
    board = store.add_source(conn, "Fixture", "ashby", "https://api.ashbyhq.com/posting-api/job-board/fixture")
    assert store.version_posting(conn, POSTING, store.profile_data(conn), store.enqueue_run(conn, "live"))
    store.record_presence(conn, board["id"], [job_id])
    original = conn.execute("""UPDATE assessments SET state='complete',result='{"outcome":"plausible"}'
                               WHERE job_id=%s RETURNING version""", (job_id,)).fetchone()
    facts = [{"id": "agents", "text": "Built production agent systems."}]

    def fetch(_board):
        assert api_client.put("/api/profile", json={"facts": facts, "languages": []}).status_code == 200
        card, = api_client.get("/api/jobs/browse?queue=review").json()["jobs"]
        assert (card["id"], card["outcome"], card["previous_assessment"]) == (job_id, "plausible", False)
        return [POSTING]

    monkeypatch.setattr(worker, "collect", fetch)
    run_id = store.enqueue_run(conn, "live")
    run = conn.execute("SELECT * FROM runs WHERE id=%s", (run_id,)).fetchone()
    worker.process_run(run)
    assert conn.execute("SELECT seen FROM runs WHERE id=%s", (run_id,)).fetchone()["seen"] == 1

    task, = claim_test_assessments(conn)
    assert task["job_id"] == job_id
    assert task["run_id"] == run_id
    assert task["version"] != original["version"]
    assert task["input"]["profile"]["facts"] == facts

    for state in ("running", "error", "complete"):
        conn.execute("UPDATE assessments SET state=%s,result='{\"outcome\":\"strong\"}' WHERE version=%s",
                     (state, task["version"]))
        card, = api_client.get("/api/jobs/browse?queue=review").json()["jobs"]
        expected = ("strong", False) if state == "complete" else ("plausible", True)
        assert (card["outcome"], card["previous_assessment"]) == expected


def test_criteria_change_rescreens_from_the_saved_facts(saves_queue_no_search, conn, api_client, monkeypatch):
    from rolewatch.store import enqueue_run, posting_id, record_presence, version_posting
    profile = {'facts': [], 'languages': [], 'criteria': SearchCriteria(residence="BR", salary_minimum=75000).model_dump()}
    posting = {'key': 'ashby:fixture:criteria-rescreen', 'company': 'Example', 'title': 'Engineer',
               'url': 'https://example.test/job', 'location': 'Remote Portugal',
               'location_scope': 'excluded', 'description': 'Build systems', 'salary': 'Not disclosed',
               'salary_cap': None, 'raw': {'employmentType': 'PART_TIME'}}
    run = enqueue_run(conn, 'live')
    conn.execute("UPDATE runs SET state='complete' WHERE id=%s", (run,))
    assert version_posting(conn, posting, profile, run)
    job_id = posting_id(posting)
    record_presence(conn, 'criteria-fixture', [job_id])
    conn.execute("""UPDATE assessments SET state='complete',result='{"outcome":"strong"}'""")
    conn.execute('UPDATE profile SET data=%s', (__import__('psycopg').types.json.Jsonb(profile),))
    before = conn.execute('SELECT current_version FROM jobs WHERE id=%s', (job_id,)).fetchone()['current_version']
    response = api_client.put('/api/criteria', json={
        **profile['criteria'], 'residence': 'PT', 'employment_types': ['full-time'], 'skills': ['Build systems'],
    })
    assert response.status_code == 200, response.text
    assert conn.execute('SELECT current_version FROM jobs WHERE id=%s', (job_id,)).fetchone()['current_version'] == before
    assert conn.execute("SELECT state FROM runs WHERE kind='rescreen'").fetchall() == [{'state': 'queued'}]

    monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
    assert process_next(None)
    job = conn.execute("SELECT current_version FROM jobs WHERE id=%s", (job_id,)).fetchone()
    assert job['current_version'] != before
    queued = conn.execute(f'SELECT state,{SCREENING_INPUT} AS input FROM assessments a WHERE version=%s',
                          (job['current_version'],)).fetchone()
    assert queued['state'] == 'queued'
    assert queued['input']['profile']['criteria']['employment_types'] == ['full-time']
    employment, = PostingFacts.model_validate(queued['input']['posting']['board_facts']).employment_types.claims
    assert employment.quote == 'PART_TIME'

    # Each later settings change re-screens from the saved facts, so each description group is read only once.
    reads = Mock(side_effect=lambda _posting, _step: (PostingFacts(), {}))
    monkeypatch.setattr(description_facts, "extract", reads)
    monkeypatch.setattr(description_facts, "location_silent", lambda _posting: False)
    monkeypatch.setattr(graph, "assess_fit", lambda *_: (graph.result("plausible", "The work matches the brief."), None, 0))
    monkeypatch.setattr(screening_runs, "db", lambda: nullcontext(conn))

    def screen():
        task, = claim_test_assessments(conn)
        worker.assess(task, graph.build_graph())
        return conn.execute("SELECT result FROM assessments WHERE version=%s", (task["version"],)).fetchone()["result"]

    # The description can offer another employment type, so the board's exclusion waits for it.
    assert (screen()["screening_criterion"], reads.call_count) == ('employment_types', 2)
    for employment_types in (['part-time'], ['part-time', 'full-time']):
        assert api_client.put('/api/criteria', json={
            **profile['criteria'], 'residence': 'PT', 'employment_types': employment_types, 'skills': ['Build systems'],
        }).status_code == 200
        assert process_next(None)
        assert screen()['outcome'] == 'plausible'
    assert reads.call_count == 2


def test_saves_and_inbox_decisions_continue_while_a_rescreen_is_preparing_jobs(saves_queue_no_search, workspace_database, monkeypatch):
    from rolewatch import store
    from tests.search_fixtures import POSTING

    criteria = SearchCriteria(residence="BR", salary_minimum=75000, skills=["Build systems"]).model_dump()
    profile = {"facts": [], "languages": [], "criteria": criteria}
    with store.db() as conn:
        store.save_profile(conn, profile)
        run_id = store.enqueue_run(conn, "search")
        postings = (POSTING, {**POSTING, "key": "fixture:second", "url": "https://example.test/second"})
        for posting in postings:
            assert store.version_posting(conn, posting, profile, run_id)
        store.record_presence(conn, "criteria-fixture", [store.posting_id(posting) for posting in postings])
        conn.execute("UPDATE runs SET state='complete' WHERE id=%s", (run_id,))
        conn.execute("""UPDATE assessments SET state='complete',result='{"outcome":"strong"}'
                        WHERE run_id=%s""", (run_id,))

    preparing, resume = Event(), Event()
    version_posting = store.version_posting
    preparing_jobs = []

    def hold_preparation(conn, posting, profile, run_id):
        preparing_jobs.append(store.posting_id(posting))
        if len(preparing_jobs) == 2:
            preparing.set()
            assert resume.wait(10)
        return version_posting(conn, posting, profile, run_id)

    monkeypatch.setattr(screening_runs, "version_posting", hold_preparation)
    monkeypatch.setattr(worker, "RESCREEN_BATCH_SIZE", 1)
    with TestClient(api.app) as client, ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(client.put, "/api/criteria", json={**criteria, "salary_minimum": 80000})
        try:
            assert first.result(timeout=3).status_code == 200
            with store.db() as conn:
                assert screening_runs.claim_run(conn, uuid4())["kind"] == "rescreen"
            with store.db() as conn:
                expire_claims(conn)
            processing = pool.submit(copy_context().run, process_next, None)
            assert preparing.wait(3)
            for minimum in (85000, 90000):
                save = pool.submit(client.put, "/api/criteria", json={**criteria, "salary_minimum": minimum})
                assert save.result(timeout=3).status_code == 200
            with store.db() as conn:
                runs = conn.execute("SELECT state FROM runs WHERE kind='rescreen' ORDER BY state").fetchall()
            assert [run["state"] for run in runs] == ["queued", "running"]
            first_job, second_job = preparing_jobs
            cards = client.get("/api/jobs/browse?queue=review").json()["jobs"]
            assert {card["id"]: card["outcome"] for card in cards} == {first_job: "strong", second_job: "strong"}
            decision = pool.submit(client.patch, f"/api/jobs/{first_job}/application", json={"status": "Submitted"})
            assert decision.result(timeout=3).status_code == 200
        finally:
            resume.set()
        assert processing.result(timeout=5)
        assert process_next(None)
        assert client.get("/api/criteria").json()["salary_minimum"] == 90000

    with store.db() as conn:
        current = conn.execute(f"""SELECT {SCREENING_INPUT} AS input FROM jobs j
                                   JOIN assessments a ON a.version=j.current_version WHERE j.id=%s""", (second_job,)).fetchone()
        assert conn.execute("SELECT status FROM jobs WHERE id=%s", (first_job,)).fetchone()["status"] == "Submitted"
        assert current["input"]["profile"]["criteria"]["salary_minimum"] == 90000


@pytest.mark.parametrize("state", ["queued", "complete"])
@pytest.mark.parametrize(("preference", "rescreen"), [
    ({"pay_period": "monthly"}, False),
    ({"salary_minimum": 180000}, True),
    ({"work_arrangements": ["remote", "hybrid"]}, True),
    ({"pay_currency": None, "salary_minimum": None}, True),
])
def test_screening_refreshes_when_search_preferences_change(saves_queue_no_search, conn, api_client, monkeypatch, state, preference, rescreen):
    from rolewatch import store
    from tests.search_fixtures import POSTING

    criteria = SearchCriteria(residence="BR", salary_minimum=75000, skills=["Build systems"]).model_dump()
    profile = {"facts": [], "languages": [], "criteria": criteria}
    store.save_profile(conn, profile)
    run_id = store.enqueue_run(conn, "live")
    assert store.version_posting(conn, POSTING, profile, run_id)
    job_id = store.posting_id(POSTING)
    store.record_presence(conn, "criteria-fixture", [job_id])
    conn.execute("UPDATE assessments SET state=%s,result=%s::jsonb WHERE job_id=%s",
                 (state, '{"outcome":"strong"}' if state == "complete" else None, job_id))

    settings = {**criteria, **preference}
    assert api_client.put("/api/criteria", json=settings).json() == settings
    runs = conn.execute("SELECT kind,state FROM runs WHERE id<>%s", (run_id,)).fetchall()
    assert runs == ([{"kind": "rescreen", "state": "queued"}] if rescreen else [])
    if rescreen:
        conn.execute("UPDATE runs SET state='complete' WHERE id=%s", (run_id,))
        monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
        assert process_next(None)
    current = conn.execute(f"""SELECT a.version, a.state, {SCREENING_INPUT} AS input FROM jobs j
                               JOIN assessments a ON a.version=j.current_version WHERE j.id=%s""", (job_id,)).fetchone()
    assert current["state"] == ("queued" if rescreen else state)
    if rescreen:
        effective = current["input"]["profile"]["criteria"]
        expected = store.screening_profile({"criteria": settings})["criteria"]
        assert all(effective[key] == expected[key] for key in preference)
        task = next(task for task in claim_test_assessments(conn) if task["version"] == current["version"])
        assert task["recheck"] is (state == "complete")


def test_screening_settings_change_preserves_submitted_job(conn, api_client):
    from rolewatch import store
    from tests.search_fixtures import POSTING

    criteria = SearchCriteria(residence="BR", salary_minimum=75000, skills=["Build systems"]).model_dump()
    profile = {"facts": [], "languages": [], "criteria": criteria}
    store.save_profile(conn, profile)
    assert store.version_posting(conn, POSTING, profile, store.enqueue_run(conn, "live"))
    job_id = store.posting_id(POSTING)
    store.record_presence(conn, "criteria-fixture", [job_id])
    store.record_status(conn, job_id, "Submitted")
    before = conn.execute("SELECT status,current_version,posting FROM jobs WHERE id=%s", (job_id,)).fetchone()
    assessments = conn.execute("SELECT version,state,input FROM assessments WHERE job_id=%s", (job_id,)).fetchall()

    assert api_client.put("/api/criteria", json={**criteria, "residence": "PT"}).status_code == 200
    assert conn.execute("SELECT status,current_version,posting FROM jobs WHERE id=%s", (job_id,)).fetchone() == before
    assert conn.execute("SELECT version,state,input FROM assessments WHERE job_id=%s", (job_id,)).fetchall() == assessments


def test_returning_posting_keeps_an_accepted_assessment_after_the_pay_target_is_retired(conn, api_client, monkeypatch):
    from rolewatch import store
    from tests.search_fixtures import POSTING

    criteria = SearchCriteria(residence="BR", salary_minimum=75000, skills=["Build systems"]).model_dump()
    profile = {"facts": [], "languages": [], "criteria": criteria}
    store.save_profile(conn, profile)
    snapshot = store.screening_profile(profile)
    snapshot["criteria"]["salary_target"] = 185000
    with monkeypatch.context() as previous_release:
        previous_release.setattr(store, "screening_profile", lambda _: snapshot)
        assert store.version_posting(conn, POSTING, profile, store.enqueue_run(conn, "live"))
    job_id = store.posting_id(POSTING)
    store.record_presence(conn, "criteria-fixture", [job_id])
    version = conn.execute("UPDATE assessments SET state='review' RETURNING version").fetchone()["version"]
    path = f"/api/jobs/{job_id}"
    assert api_client.post(f"{path}/review", json={"decision": "accept", "version": version}).status_code == 200

    refresh = store.enqueue_run(conn, "search")
    assert not store.version_posting(conn, POSTING, profile, refresh)
    assert conn.execute("SELECT disposition FROM run_postings WHERE run_id=%s", (refresh,)).fetchone()["disposition"] == "reused"

    for description in ("Build a new data platform.", "Lead the analytics team."):
        changed = {**POSTING, "description": description}
        assert store.version_posting(conn, changed, profile, store.enqueue_run(conn, "live"))
        conn.execute("""UPDATE assessments SET state='complete',result='{"outcome":"strong"}'
                        WHERE state='queued'""")
    assert api_client.put("/api/criteria", json={**criteria, "pay_period": "monthly"}).status_code == 200
    assert not store.version_posting(conn, POSTING, store.profile_data(conn), store.enqueue_run(conn, "live"))
    detail = api_client.get(path).json()
    assert (detail["version"], detail["outcome"], detail["previous_assessment"]) == (version, "plausible", False)


def test_workspace_startup_preserves_saved_search_preferences(workspace_database, profile):
    from rolewatch import store

    criteria = {"titles": ["Senior Data Scientist"], "avoid": [],
                "skills": ["Senior hands-on data product engineering, including production pipelines and predictive models",
                           "Custom data contracts"]}
    with store.db() as conn:
        store.save_profile(conn, {**profile, "criteria": criteria})


    with TestClient(api.app) as client:
        assert client.get("/api/profile").status_code == 200
    with store.db() as conn:
        assert store.profile_data(conn)["criteria"] == criteria


def test_first_search_requires_residence_and_work_but_accepts_optional_pay(api_client, conn):
    criteria = api_client.get("/api/criteria").json()
    assert criteria["residence"] is None
    assert criteria["salary_minimum"] is None
    assert screening_runs.queue_match(conn) is None
    ready = {**criteria, "residence": "PT", "work_arrangements": ["hybrid", "onsite"], "skills": ["Build data platforms"]}
    for field, missing in (("residence", None), ("skills", [])):
        assert api_client.put("/api/criteria", json={**ready, field: missing}).status_code == 422
    # The save queues the first search; a refresh before it starts does not queue another.
    assert api_client.put("/api/criteria", json=ready).json() == ready
    assert conn.execute("SELECT kind,state FROM runs").fetchall() == [{"kind": "search", "state": "queued"}]
    assert screening_runs.queue_match(conn) is None


def test_resume_migration_drops_the_retired_evidence_and_count(conn):
    from psycopg.types.json import Jsonb
    from rolewatch.migrations import resume_import

    old = {"facts": [], "languages": [], "resume_evidence": [], "resume": {"filename": "cv.pdf", "count": 0}}
    conn.execute("UPDATE profile SET data=%s", (Jsonb(old),))
    resume_import.drop_evidence(conn, 43)
    assert conn.execute("SELECT data FROM profile").fetchone()["data"] == {
        "facts": [], "languages": [], "resume": {"filename": "cv.pdf"}}


def test_migration_moves_preferred_employers_to_companies_to_cover(conn):
    from rolewatch import store
    from rolewatch.migrations import companies_to_cover

    store.add_source(conn, "Watched Co", "lever", "https://api.lever.co/v0/postings/watched")
    conn.execute("""UPDATE profile SET data=jsonb_set(data, '{criteria}', COALESCE(data->'criteria', '{}')
                    || '{"preferred_employers": ["  Initech  Inc. ", "initech", "Watched  co"], "residence": "BR"}')""")
    conn.execute("RESET ROLE")
    conn.execute("DROP TABLE covered_companies")
    companies_to_cover.migrate(conn, 54)
    conn.execute("SET LOCAL ROLE rolewatch_workspace")
    # A company whose board is watched is already covered, so only Initech moves, once, under its registry key.
    assert conn.execute("SELECT key,name FROM covered_companies").fetchall() == [{"key": "initech", "name": "Initech Inc."}]
    criteria = conn.execute("SELECT data->'criteria' AS criteria FROM profile").fetchone()["criteria"]
    assert "preferred_employers" not in criteria and criteria["residence"] == "BR"

import os

import pytest

from rolewatch.criteria import SearchCriteria, configured_queries, criteria_from
from rolewatch.resume import ResumeImport, merge, preview, statements

TEXT = """Skills
• Rust, robotics and machine learning benchmarks
Work History
Staff Engineer | Example Company
• Built production retrieval services and
  shipped a hybrid search API.
• Led evaluation for deployed agent workflows.
Education
• Completed a technical course at Example University.
"""
EVIDENCE = [
    "Built production retrieval services and shipped a hybrid search API.",
    "Led evaluation for deployed agent workflows.",
]
PROFILE = {"facts": [{"id": "manual", "text": "Led a data modeling project."}], "languages": ["english"]}


def test_saved_criteria_replace_the_defaults_and_drive_discovery_queries():
    assert criteria_from(PROFILE) == SearchCriteria().model_dump()
    desired = SearchCriteria(titles=[" Staff Data Engineer ", "staff data engineer", "AI Architect"],
                             skills=["MCP", "Agent evaluation"], avoid=[], salary_reference=150000, salary_preferred=185000)
    data = {**PROFILE, "criteria": desired.model_dump()}
    assert criteria_from(data)["titles"] == ["Staff Data Engineer", "AI Architect"]
    assert criteria_from(data)["avoid"] == [] and criteria_from(data)["salary_reference"] == 150000
    assert [lookup[0] for lookup in configured_queries(data)] == ["Target roles", "Target work"]
    assert "MCP" in configured_queries(data)[1][1]
    # A profile saved before a field existed picks up that field's default.
    assert criteria_from({"criteria": {"titles": ["AI Architect"]}})["avoid"] == SearchCriteria().avoid
    # Criteria saved before wanted work was required still load.
    assert criteria_from({"criteria": {"titles": ["AI Architect"], "skills": []}})["skills"] == []
    with pytest.raises(ValueError, match="at least the reference"):
        SearchCriteria(salary_reference=200000, salary_preferred=150000)


def test_resume_preserves_literal_work_statements_and_skips_skills_lists():
    assert statements(TEXT) == EVIDENCE
    proposed = preview(PROFILE, TEXT, "private/folder/resume.pdf")
    assert proposed["filename"] == "resume.pdf"
    assert proposed["retired"] == []
    assert proposed["candidates"][0]["source"] == EVIDENCE[0]


def test_resume_reimport_keeps_corrections_and_manual_facts():
    corrected = "Owned the retrieval API and shipped hybrid search."
    first = ResumeImport(filename="first.pdf", candidates=[
        {"source": EVIDENCE[0], "text": corrected}, {"source": EVIDENCE[1], "text": EVIDENCE[1]},
    ])
    saved = merge(PROFILE, first, "today")
    previewed = preview(saved, TEXT, "first.pdf")
    assert previewed["candidates"][0]["text"] == corrected
    assert all(item["existing"] for item in previewed["candidates"])
    updated = merge(saved, first, "today")
    assert saved["facts"] == updated["facts"]
    # A revised résumé retires the unedited item. The original manual fact
    # and an explicitly corrected item stay as supplemental evidence.
    revision = ResumeImport(filename="next.pdf", candidates=[
        {"source": "Owned the technical design of observability tools.", "text": "Owned the technical design of observability tools."},
    ])
    revised = merge(saved, revision, "tomorrow")
    assert {row["text"] for row in revised["facts"]} == {
        PROFILE["facts"][0]["text"], corrected, revision.candidates[0].text,
    }
    assert [item["preserved"] for item in preview(saved, f"• {revision.candidates[0].text}", "next.pdf")["retired"]] == [True, False]


def test_exact_existing_cv_import_does_not_duplicate_a_saved_fact():
    original = {"id": "cv-kilo-example", "text": "At Kilo Code: " + EVIDENCE[0]}
    profile = {**PROFILE, "facts": [original]}
    row = preview(profile, TEXT, "cv.pdf")["candidates"][0]
    saved = merge(profile, ResumeImport(filename="cv.pdf", candidates=[row]), "today")
    assert saved["facts"] == [original]


@pytest.mark.skipif(not os.getenv("ROLEWATCH_TEST_DB_URL"), reason="requires a disposable Postgres database")
def test_api_keeps_criteria_and_experience_separate_and_retrieval_embeds_each_fact_once(monkeypatch):
    from fastapi.testclient import TestClient

    from rolewatch import retrieval
    from rolewatch.api import app
    from rolewatch.store import db

    monkeypatch.setenv("DATABASE_URL", os.environ["ROLEWATCH_TEST_DB_URL"])
    with TestClient(app) as client:
        initial = client.get("/api/profile").json()
        assert "criteria" not in initial
        criteria = client.get("/api/criteria").json()
        criteria.update(titles=["AI Architect"], skills=["Knowledge graphs"], avoid=["Presales"], salary_reference=146000)
        assert client.put("/api/criteria", json=criteria).json() == criteria
        drafted = client.post("/api/profile/resume/preview", json={"text": TEXT}).json()
        assert client.get("/api/profile").json()["facts"] == initial["facts"]
        request = {"filename": drafted["filename"], "candidates": drafted["candidates"]}
        first = client.put("/api/profile/resume", json=request).json()
        assert first["resume"]["count"] == 2
        assert len(first["facts"]) == len(initial["facts"]) + 2
        saved = client.put("/api/profile", json={"facts": first["facts"], "languages": [" English", "english"]}).json()
        assert saved["languages"] == ["english"] and saved["resume"] == first["resume"]
        assert client.get("/api/criteria").json() == criteria
        assert client.put("/api/criteria", json={**criteria, "skills": []}).status_code == 422
        duplicate = {"facts": [first["facts"][0]] * 2, "languages": []}
        assert client.put("/api/profile", json=duplicate).status_code == 422

    embedded = []
    base = retrieval.local_embedding
    monkeypatch.setattr(retrieval, "local_embedding", lambda text: embedded.append(text) or base(text))
    with db() as conn:
        found = retrieval.retrieve(conn, first["facts"], "hybrid search retrieval services", "manual")
        assert found[0]["text"] == EVIDENCE[0] and found[0] in first["facts"]
        assert set(EVIDENCE) <= set(embedded)
        embedded.clear()
        retrieval.retrieve(conn, first["facts"], "evaluation of agent workflows", "manual")
        assert embedded == ["evaluation of agent workflows"]


def test_search_brief_migrates_effective_minimum_and_rejects_invalid_target():
    old = criteria_from({'criteria': {'salary_reference': 160000, 'salary_preferred': 190000}})
    assert old['salary_minimum'] == 120000
    assert old['salary_target'] == 190000
    assert old['residence'] == 'BR'
    with pytest.raises(ValueError):
        SearchCriteria(salary_minimum=120000, salary_target=100000)


def test_location_evaluation_uses_residence_and_preserves_unknown():
    from rolewatch.collector import location_for
    assert location_for('Remote - Europe', 'PT') == 'eligible'
    assert location_for('Remote - Europe', 'BR') == 'excluded'
    assert location_for('Remote worldwide except Portugal', 'PT') == 'excluded'
    assert location_for('Remote', 'PT') == 'unknown'


def test_resume_skills_are_reviewable_matching_facts_and_refresh_preserves_manual():
    from rolewatch.resume import extract_skills
    assert extract_skills('Python, SQL and Snowflake; javascript and C++') == ['Python', 'SQL', 'JavaScript', 'Snowflake']
    proposed = preview(PROFILE, 'Skills\nPython, SQL', 'cv.txt')
    assert proposed['skills'] == ['Python', 'SQL']
    saved = merge(PROFILE, ResumeImport(filename='cv.txt', candidates=[], skills=['Python', 'SQL']), 'today')
    assert {'Skill: Python', 'Skill: SQL'} <= {f['text'] for f in saved['facts']}
    saved['facts'].append({'id': 'skill-manual-abc', 'text': 'Skill: Rust'})
    refreshed = merge(saved, ResumeImport(filename='new.txt', candidates=[], skills=['SQL']), 'tomorrow')
    assert {f['text'] for f in refreshed['facts']} == {'Led a data modeling project.', 'Skill: SQL', 'Skill: Rust'}


def test_docx_reader_extracts_paragraphs():
    from io import BytesIO
    from zipfile import ZipFile
    from rolewatch.resume import docx_text
    data = BytesIO()
    with ZipFile(data, 'w') as doc:
        doc.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Python and SQL</w:t></w:r></w:p></w:body></w:document>')
    assert docx_text(data.getvalue()) == 'Python and SQL'
    with pytest.raises(ValueError, match='Could not read'):
        docx_text(b'not a document')


@pytest.mark.skipif(not os.getenv('ROLEWATCH_TEST_DB_URL'), reason='requires a disposable Postgres database')
def test_resume_txt_and_docx_preview_uploads(monkeypatch):
    from io import BytesIO
    from zipfile import ZipFile
    from fastapi.testclient import TestClient
    from rolewatch.api import app
    monkeypatch.setenv('DATABASE_URL', os.environ['ROLEWATCH_TEST_DB_URL'])
    data = BytesIO()
    with ZipFile(data, 'w') as doc:
        doc.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Python and SQL</w:t></w:r></w:p></w:body></w:document>')
    with TestClient(app) as client:
        for content_type, body in [('text/plain', b'Python and SQL'), ('application/vnd.openxmlformats-officedocument.wordprocessingml.document', data.getvalue())]:
            response = client.post('/api/profile/resume/preview', content=body, headers={'Content-Type': content_type, 'X-Resume-Name': 'cv'})
            assert response.status_code == 200, response.text
            assert response.json()['skills'] == ['Python', 'SQL']


def test_criteria_change_reversions_existing_location_for_new_residence(monkeypatch):
    from contextlib import nullcontext
    from fastapi.testclient import TestClient
    from rolewatch import api
    from rolewatch.store import db, digest, enqueue_run, initialize, record_presence, version_posting
    if not os.getenv('ROLEWATCH_TEST_DB_URL'):
        pytest.skip('requires disposable Postgres')
    monkeypatch.setenv('DATABASE_URL', os.environ['ROLEWATCH_TEST_DB_URL'])
    initialize()
    with db() as conn:
        monkeypatch.setattr(api, 'db', lambda: nullcontext(conn))
        profile = {'facts': [], 'languages': [], 'criteria': SearchCriteria().model_dump()}
        posting = {'key': 'fixture:criteria-rescreen', 'company': 'Example', 'title': 'Engineer',
                   'url': 'https://example.test/job', 'location': 'Remote Portugal',
                   'location_scope': 'excluded', 'description': 'Build systems', 'salary': 'Not disclosed',
                   'salary_usd_max': None, 'required_languages': [], 'raw': {}}
        run = enqueue_run(conn, 'live')
        assert version_posting(conn, posting, profile, 'manual', run)
        job_id = digest(posting['key'])[:24]
        record_presence(conn, 'criteria-fixture', [job_id])
        conn.execute('UPDATE profile SET data=%s', (__import__('psycopg').types.json.Jsonb(profile),))
        before = conn.execute('SELECT current_version FROM jobs WHERE id=%s', (job_id,)).fetchone()['current_version']
        response = TestClient(api.app).put('/api/criteria', json={**profile['criteria'], 'residence': 'PT'})
        assert response.status_code == 200, response.text
        job = conn.execute("SELECT current_version, posting->>'location_scope' AS scope FROM jobs WHERE id=%s", (job_id,)).fetchone()
        assert job['scope'] == 'brazil' and job['current_version'] != before
        assert conn.execute('SELECT state FROM assessments WHERE version=%s', (job['current_version'],)).fetchone()['state'] == 'queued'
        conn.rollback()


def test_employer_hq_requires_explicit_country_and_quote():
    from rolewatch.collector import employer_headquarters
    assert employer_headquarters('We are headquartered in Lisbon, Portugal. Work remotely from Brazil.') == ('PT', 'headquartered in Lisbon, Portugal')
    assert employer_headquarters('Work remotely from Brazil. Our team serves Portugal.') == (None, None)
    assert employer_headquarters('We have offices in Brazil and Portugal.') == (None, None)


def test_local_headquarters_exclusion_requires_verbatim_evidence():
    from rolewatch.graph import facts_gate
    base = {'location': 'Remote worldwide', 'location_scope': 'brazil', 'required_languages': [],
            'salary_usd_max': None, 'salary': 'Not disclosed', 'description': 'We are headquartered in Brazil.',
            'employer_hq_country': 'BR', 'employer_hq_evidence': 'headquartered in Brazil'}
    profile = {'facts': [], 'languages': [], 'criteria': {'employer_preference': 'exclude-local'}}
    assert facts_gate(base, profile)['outcome'] == 'excluded'
    assert facts_gate({**base, 'description': 'Remote team.', 'employer_hq_evidence': None}, profile)['outcome'] == 'deferred'
    assert facts_gate({**base, 'description': 'Remote team.', 'employer_hq_evidence': 'invented evidence'}, profile)['outcome'] == 'deferred'


def test_prefer_abroad_orders_known_foreign_headquarters_first(monkeypatch):
    from contextlib import nullcontext
    from fastapi.testclient import TestClient
    from psycopg.types.json import Jsonb
    from rolewatch import api
    from rolewatch.store import db, digest, enqueue_run, initialize, record_presence, version_posting
    if not os.getenv('ROLEWATCH_TEST_DB_URL'):
        pytest.skip('requires disposable Postgres')
    monkeypatch.setenv('DATABASE_URL', os.environ['ROLEWATCH_TEST_DB_URL'])
    initialize()
    with db() as conn:
        monkeypatch.setattr(api, 'db', lambda: nullcontext(conn))
        profile = {'facts': [], 'languages': [], 'criteria': SearchCriteria(employer_preference='abroad').model_dump()}
        conn.execute('UPDATE profile SET data=%s', (Jsonb(profile),))
        run = enqueue_run(conn, 'live')
        for name, description in [('foreign', 'We are headquartered in Portugal.'), ('unknown', 'Remote team.'), ('local', 'We are headquartered in Brazil.')]:
            posting = {'key': 'fixture:hq:' + name, 'company': 'HQ regression', 'title': 'HQ ranking fixture',
                       'url': 'https://example.test/' + name, 'location': 'Remote worldwide', 'location_scope': 'brazil',
                       'description': description, 'salary': 'Not disclosed', 'salary_usd_max': None, 'required_languages': [], 'raw': {}}
            assert version_posting(conn, posting, profile, 'manual', run)
            job_id = digest(posting['key'])[:24]
            record_presence(conn, 'hq-fixture', [job_id])
            conn.execute("UPDATE assessments SET state='complete',result=%s WHERE job_id=%s", (Jsonb({'outcome': 'plausible'}), job_id))
        response = TestClient(api.app).get('/api/jobs/browse', params={'queue': 'review', 'title': 'HQ ranking fixture'})
        assert response.status_code == 200, response.text
        assert response.json()['jobs'][0]['id'] == digest('fixture:hq:foreign')[:24]
        assert len(response.json()['jobs']) == 3
        conn.rollback()


def test_resume_preview_marks_saved_unchanged_experience_removed_if_deselected():
    original = ResumeImport(filename='cv.pdf', candidates=[{'source': EVIDENCE[0], 'text': EVIDENCE[0]}, {'source': EVIDENCE[1], 'text': 'Edited experience statement.'}])
    saved = merge(PROFILE, original, 'today')
    candidates = preview(saved, TEXT, 'cv.pdf')['candidates']
    assert candidates[0]['retire_on_deselect'] == EVIDENCE[0]
    assert candidates[1]['retire_on_deselect'] is None
    assert not preview(PROFILE, TEXT, 'cv.pdf')['candidates'][0]['retire_on_deselect']


def test_location_exclusions_and_geographic_coverage():
    from rolewatch.collector import location_for
    assert location_for('Remote South America', 'MX') == 'excluded'
    assert location_for('Remote anywhere in Europe', 'BR') == 'excluded'
    assert location_for('Remote worldwide except Europe', 'PT') == 'excluded'
    assert location_for('Remote worldwide excluding Brazil, Portugal and Canada', 'PT') == 'excluded'
    assert location_for('Remote worldwide excluding Europe', 'BR') == 'eligible'


def test_headquarters_ignores_countries_named_only_for_offices():
    from rolewatch.collector import employer_headquarters
    assert employer_headquarters('Headquartered in London, with offices in Brazil.') == (None, None)


def test_legacy_structured_location_exclusion_stays_enforced():
    from rolewatch.graph import facts_gate
    posting = {'location': 'Not disclosed', 'location_scope': 'excluded', 'required_languages': [],
               'salary_usd_max': None, 'salary': 'Not disclosed', 'description': 'Build systems.'}
    assert facts_gate(posting, {'languages': [], 'criteria': {}})['outcome'] == 'excluded'


def test_unchanged_brazil_posting_without_hq_does_not_requeue(monkeypatch):
    from rolewatch.store import db, enqueue_run, initialize, version_posting
    if not os.getenv('ROLEWATCH_TEST_DB_URL'):
        pytest.skip('requires disposable Postgres')
    monkeypatch.setenv('DATABASE_URL', os.environ['ROLEWATCH_TEST_DB_URL'])
    initialize()
    profile = {'facts': [], 'languages': [], 'criteria': {'salary_reference': 144000, 'salary_preferred': 185000}}
    posting = {'key': 'fixture:unchanged-no-hq', 'company': 'Example', 'title': 'Engineer',
               'url': 'https://example.test/no-hq', 'location': 'Brazil remote', 'location_scope': 'brazil',
               'description': 'Build systems.', 'salary': 'Not disclosed', 'salary_usd_max': None,
               'required_languages': [], 'raw': {}}
    with db() as conn:
        run = enqueue_run(conn, 'live')
        assert version_posting(conn, posting, profile, 'manual', run)
        assessment = conn.execute("SELECT version,input FROM assessments WHERE input->'posting'->>'key'=%s", (posting['key'],)).fetchone()
        assert 'employer_hq_country' not in assessment['input']['posting']
        conn.execute("UPDATE assessments SET state='complete' WHERE version=%s", (assessment['version'],))
        assert not version_posting(conn, posting, profile, 'manual', run)
        conn.rollback()


def test_local_postings_follow_residence_without_needing_a_remote_label():
    from rolewatch.collector import location_for

    assert location_for('Warsaw, Poland', 'PL') == 'unknown'
    assert location_for('Warsaw, Poland', 'IN') == 'excluded'
    assert location_for('Pune, India | Warsaw, Poland', 'BR') == 'excluded'
    assert location_for('Pune, India | Campinas, Brazil', 'BR') == 'unknown'
    assert location_for('Pune, India | Unspecified office', 'BR') == 'unknown'


def test_migrating_the_old_brief_removes_off_target_work_and_preserves_custom_choices():
    from rolewatch.criteria import migrate_work_criteria

    old = {"titles": ["Senior Data Scientist", "Senior Data Engineer", "My custom role"],
           "skills": ["Production agent orchestration", "Data platform architecture",
                      "Senior hands-on data product engineering, including production pipelines and predictive models",
                      "My custom work"],
           "avoid": ["Presales"], "residence": "PT", "employer_preference": "exclude-local"}
    updated = migrate_work_criteria(old)
    assert updated["titles"] == ["Senior Data Engineer", "My custom role"]
    assert updated["skills"][-1] == "My custom work"
    assert {"Data engineering and architecture", "Applied AI and agent engineering"} <= {
        target.split(":")[0] for target in updated["skills"]
    }
    assert updated["avoid"][0] == "Presales" and updated["employer_preference"] == "exclude-local"
    assert updated["residence"] == "PT"
    assert migrate_work_criteria(updated) == updated


@pytest.mark.skipif(not os.getenv("ROLEWATCH_TEST_DB_URL"), reason="requires a disposable Postgres database")
def test_screening_upgrade_migrates_and_queues_existing_open_jobs_once(monkeypatch):
    from rolewatch.store import POLICY, db, enqueue_run, initialize, posting_id, record_presence, version_posting
    from psycopg.types.json import Jsonb

    monkeypatch.setenv("DATABASE_URL", os.environ["ROLEWATCH_TEST_DB_URL"])
    initialize()
    old = {"facts": [], "languages": [], "criteria": {
        "titles": ["Senior Data Scientist", "Senior Data Engineer"],
        "skills": ["Senior hands-on data product engineering, including production pipelines and predictive models"],
    }}
    posting = {"key": "fixture:policy-migration", "url": "https://example.test/policy-migration",
               "location": "Remote worldwide", "title": "Engineer", "company": "Employer",
               "description": "Build data platforms.", "required_languages": [], "salary": "Not disclosed"}
    job_id = posting_id(posting)
    with db() as conn:
        previous = conn.execute("SELECT data,screening_policy FROM profile").fetchone()
        conn.execute("UPDATE profile SET data=%s,screening_policy=NULL", (Jsonb(old),))
        run_id = enqueue_run(conn, "live")
        assert version_posting(conn, posting, old, "manual", run_id)
        record_presence(conn, "migration-test", [job_id])
    try:
        initialize()
        initialize()
        with db() as conn:
            profile = conn.execute("SELECT data,screening_policy FROM profile").fetchone()
            assert profile["screening_policy"] == POLICY
            assert profile["data"]["criteria"]["titles"] == ["Senior Data Engineer"]
            assert [row["state"] for row in conn.execute("SELECT state FROM assessments WHERE job_id=%s AND run_id<>%s", (job_id, run_id))] == ["queued"]
    finally:
        with db() as conn:
            upgraded_runs = conn.execute("SELECT DISTINCT run_id FROM assessments WHERE job_id=%s AND run_id<>%s", (job_id, run_id)).fetchall()
            for table in ("assessments", "job_sources"):
                conn.execute(f"DELETE FROM {table} WHERE job_id=%s", (job_id,))
            conn.execute("DELETE FROM jobs WHERE id=%s", (job_id,))
            conn.execute("DELETE FROM runs WHERE id=ANY(%s)", ([run_id, *(row["run_id"] for row in upgraded_runs)],))
            conn.execute("UPDATE profile SET data=%s,screening_policy=%s", (Jsonb(previous["data"]), previous["screening_policy"]))


def test_migration_preserves_explicit_custom_targets_and_exclusions():
    from rolewatch.criteria import migrate_work_criteria, OFF_TARGET_WORK

    custom = {"titles": ["Senior Data Scientist"], "skills": ["Computer vision research"], "avoid": []}
    migrated = migrate_work_criteria(custom)
    assert migrated["titles"] == custom["titles"]
    assert migrated["skills"] == custom["skills"]
    assert migrated["avoid"] == []
    custom["avoid"] = ["External consulting"]
    assert migrate_work_criteria(custom)["avoid"] == custom["avoid"]
    custom["avoid"].append("General product engineering where AI is incidental")
    assert migrate_work_criteria(custom)["avoid"] == ["External consulting", OFF_TARGET_WORK]


@pytest.mark.skipif(not os.getenv("ROLEWATCH_TEST_DB_URL"), reason="requires a disposable Postgres database")
@pytest.mark.parametrize("repost", [False, True])
def test_unchanged_employer_deferrals_retry_once_due_with_a_fresh_checkpoint(monkeypatch, repost):
    from contextlib import nullcontext
    from unittest.mock import Mock
    from langgraph.checkpoint.memory import InMemorySaver
    from rolewatch import graph, worker
    from rolewatch.store import db, enqueue_run, ingest_posting, initialize, posting_id, version_posting

    monkeypatch.setenv("DATABASE_URL", os.environ["ROLEWATCH_TEST_DB_URL"])
    initialize()
    verifier = Mock(side_effect=[None, ("US", "Headquarters: United States", "https://example.com/about")])
    monkeypatch.setattr(graph, "verify_employer", verifier)
    workflow = graph.build_graph(InMemorySaver())
    profile = {"criteria": {"employer_preference": "exclude-local"}, "languages": [], "facts": []}
    posting = {"key": "employer-retry:regression", "title": "Data Engineer", "company": "Example",
               "url": "https://job-boards.greenhouse.io/example/jobs/1001", "location": "Remote Brazil",
               "description": "Own production data pipelines. " * 10, "salary": "Not disclosed", "required_languages": []}
    with db() as conn:
        monkeypatch.setattr(worker, "db", lambda: nullcontext(conn))
        job_id = posting_id(posting)
        first = enqueue_run(conn, "live")
        assert ingest_posting(conn, posting, profile, "model", first)[1]
        latest = lambda: conn.execute("SELECT * FROM assessments WHERE job_id=%s", (job_id,)).fetchone()
        worker.process_assessment(latest(), workflow)
        assert latest()["result"]["employer_retry"]
        repeat = enqueue_run(conn, "live")
        assert not version_posting(conn, posting, profile, "model", repeat)
        conn.execute("UPDATE assessments SET retry_after=now() - interval '1 second' WHERE job_id=%s", (job_id,))
        if repost:
            refreshed = {**posting, "url": posting["url"].removesuffix("1001") + "1002", "key": "employer-retry:copy"}
        else:
            refreshed = {**posting, "url": posting["url"] + "?updated"}
        assert ingest_posting(conn, refreshed, profile, "model", repeat)[1]
        assert not ingest_posting(conn, refreshed, profile, "model", repeat)[1]
        worker.process_assessment(latest(), workflow)
        assert verifier.call_count == 2
        assert "Add verified experience" in latest()["result"]["reason"]
        assert not version_posting(conn, posting, profile, "model", enqueue_run(conn, "live"))
        conn.rollback()

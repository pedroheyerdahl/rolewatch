import pytest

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
"""
EVIDENCE = [
    "Built production retrieval services and shipped a hybrid search API.",
    "Led evaluation for deployed agent workflows.",
]


def test_api_keeps_criteria_and_experience_separate_and_retrieval_embeds_each_fact_once(monkeypatch, conn, api_client):
    from rolewatch import retrieval

    initial = api_client.get("/api/profile").json()
    assert "criteria" not in initial
    criteria = api_client.get("/api/criteria").json()
    criteria.update(titles=["AI Architect"], skills=["Knowledge graphs"], avoid=["Presales"], salary_reference=146000,
                    employer_locations=["EUROPE", "CA"])
    assert api_client.put("/api/criteria", json=criteria).json() == criteria
    drafted = api_client.post("/api/profile/resume/preview", json={"text": TEXT}).json()
    assert api_client.get("/api/profile").json()["facts"] == initial["facts"]
    request = {"filename": drafted["filename"], "candidates": drafted["candidates"]}
    first = api_client.put("/api/profile/resume", json=request).json()
    assert first["resume"]["count"] == 2
    assert len(first["facts"]) == len(initial["facts"]) + 2
    saved = api_client.put("/api/profile", json={"facts": first["facts"], "languages": [" English", "english"]}).json()
    assert saved["languages"] == ["english"] and saved["resume"] == first["resume"]
    assert api_client.get("/api/criteria").json() == criteria
    assert api_client.put("/api/criteria", json={**criteria, "skills": []}).status_code == 422
    assert api_client.put("/api/criteria", json={**criteria, "employer_locations": ["UNKNOWN"]}).status_code == 422
    duplicate = {"facts": [first["facts"][0]] * 2, "languages": []}
    assert api_client.put("/api/profile", json=duplicate).status_code == 422
    credential = {"id": "cert-example", "name": "Cloud Architecture", "organization": "Example Institute"}
    qualified = api_client.put("/api/profile", json={**saved, "certifications": [credential]}).json()
    qualification, = [fact for fact in qualified["facts"] if fact["id"].startswith("credential-")]
    assert qualification["text"] == "Certification: Cloud Architecture · Example Institute"
    assert qualification in api_client.get("/api/profile").json()["facts"]
    assert api_client.put("/api/profile", json={**qualified, "certifications": []}).json()["facts"] == saved["facts"]

    embedded = []
    base = retrieval.local_embedding
    monkeypatch.setattr(retrieval, "local_embedding", lambda text: embedded.append(text) or base(text))
    assert qualification in retrieval.retrieve(conn, [qualification], "Cloud Architecture", "manual")
    embedded.clear()
    found = retrieval.retrieve(conn, first["facts"], "hybrid search retrieval services", "manual")
    assert found[0]["text"] == EVIDENCE[0] and found[0] in first["facts"]
    assert set(EVIDENCE) <= set(embedded)
    embedded.clear()
    retrieval.retrieve(conn, first["facts"], "evaluation of agent workflows", "manual")
    assert embedded == ["evaluation of agent workflows"]


def test_resume_txt_and_docx_preview_uploads(api_client):
    from io import BytesIO
    from zipfile import ZipFile
    data = BytesIO()
    with ZipFile(data, 'w') as doc:
        doc.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Python and SQL</w:t></w:r></w:p></w:body></w:document>')
    for content_type, body in [('text/plain', b'Python and SQL'), ('application/vnd.openxmlformats-officedocument.wordprocessingml.document', data.getvalue())]:
        response = api_client.post('/api/profile/resume/preview', content=body, headers={'Content-Type': content_type, 'X-Resume-Name': 'cv'})
        assert response.status_code == 200, response.text
        assert response.json()['skills'] == ['Python', 'SQL']


def test_criteria_change_reversions_existing_location_for_new_residence(conn, api_client):
    from rolewatch.store import digest, enqueue_run, record_presence, version_posting
    profile = {'facts': [], 'languages': [], 'criteria': SearchCriteria().model_dump()}
    posting = {'key': 'fixture:criteria-rescreen', 'company': 'Example', 'title': 'Engineer',
               'url': 'https://example.test/job', 'location': 'Remote Portugal',
               'location_scope': 'excluded', 'description': 'Build systems', 'salary': 'Not disclosed',
               'salary_usd_max': None, 'required_languages': [], 'raw': {'employmentType': 'PART_TIME'}}
    run = enqueue_run(conn, 'live')
    assert version_posting(conn, posting, profile, 'manual', run)
    job_id = digest(posting['key'])[:24]
    record_presence(conn, 'criteria-fixture', [job_id])
    conn.execute('UPDATE profile SET data=%s', (__import__('psycopg').types.json.Jsonb(profile),))
    before = conn.execute('SELECT current_version FROM jobs WHERE id=%s', (job_id,)).fetchone()['current_version']
    response = api_client.put('/api/criteria', json={
        **profile['criteria'], 'residence': 'PT', 'employment_types': ['full-time'], 'skills': ['Build systems'],
    })
    assert response.status_code == 200, response.text
    job = conn.execute("SELECT current_version, posting->>'location_scope' AS scope FROM jobs WHERE id=%s", (job_id,)).fetchone()
    assert job['scope'] == 'unknown' and job['current_version'] != before
    queued = conn.execute('SELECT state,input FROM assessments WHERE version=%s',
                          (job['current_version'],)).fetchone()
    from rolewatch.graph import facts_gate
    assert queued['state'] == 'queued'
    assert facts_gate(queued['input']['posting'], queued['input']['profile'])['evidence'][0]['quote'] == 'PART_TIME'


@pytest.mark.parametrize('trigger', ['save', 'collect'])
def test_retired_headquarters_exclusion_requeues_open_assessments(conn, api_client, monkeypatch, trigger):
    from psycopg.types.json import Jsonb
    from rolewatch import store

    profile = {'facts': [], 'languages': [], 'criteria': {
        'skills': ['Build systems'], 'employer_location_mode': 'exclude', 'employer_locations': ['BR'],
    }}
    conn.execute('UPDATE profile SET data=%s', (Jsonb(profile),))
    base_posting = {'company': 'Example', 'title': 'Engineer', 'location': 'Remote Brazil',
               'location_scope': 'brazil', 'description': 'We are headquartered in Brazil.',
               'salary': 'Not disclosed', 'salary_usd_max': None, 'raw': {}}
    run = store.enqueue_run(conn, 'live')
    postings = {}
    with monkeypatch.context() as before_change:
        before_change.setattr(store, 'has_retired_employer_exclusions', lambda _: False, raising=False)
        for cause, reason in [
            ('headquarters', 'The hiring employer’s headquarters is outside your location preferences.'),
            ('pay', 'The published comparable annual maximum is below your minimum.'),
        ]:
            posting = {**base_posting, 'key': f'fixture:retired-hq-filter-{cause}',
                       'url': f'https://example.test/retired-hq-filter-{cause}'}
            assert store.version_posting(conn, posting, profile, 'manual', run)
            job_id = store.digest(posting['key'])[:24]
            store.record_presence(conn, 'hq-fixture', [job_id])
            conn.execute("UPDATE assessments SET state='complete', result=%s WHERE job_id=%s", (
                Jsonb({'outcome': 'excluded', 'location_scope': 'brazil', 'employer_hq_country': 'BR', 'reason': reason}), job_id))
            postings[cause] = (posting, job_id)

    criteria = api_client.get('/api/criteria').json()
    assert criteria['employer_locations'] == []
    if trigger == 'save':
        response = api_client.put('/api/criteria', json=criteria)
        assert response.status_code == 200, response.text
    else:
        run = store.enqueue_run(conn, 'live')
        for posting, _ in postings.values():
            store.version_posting(conn, posting, profile, 'manual', run)

    for cause, (_, job_id) in postings.items():
        current = conn.execute("SELECT a.state, a.input FROM jobs j JOIN assessments a ON a.version=j.current_version WHERE j.id=%s",
                               (job_id,)).fetchone()
        assert current['state'] == ('queued' if cause == 'headquarters' else 'complete')
        if cause == 'headquarters':
            assert current['input']['profile']['criteria'] == criteria


def test_unchanged_brazil_posting_without_hq_does_not_requeue(conn):
    from rolewatch.store import enqueue_run, version_posting
    profile = {'facts': [], 'languages': [], 'criteria': {'salary_reference': 144000, 'salary_preferred': 185000}}
    posting = {'key': 'fixture:unchanged-no-hq', 'company': 'Example', 'title': 'Engineer',
               'url': 'https://example.test/no-hq', 'location': 'Brazil remote', 'location_scope': 'brazil',
               'description': 'Build systems.', 'salary': 'Not disclosed', 'salary_usd_max': None,
               'required_languages': [], 'raw': {}}
    run = enqueue_run(conn, 'live')
    assert version_posting(conn, posting, profile, 'manual', run)
    assessment = conn.execute("SELECT version,input FROM assessments WHERE input->'posting'->>'key'=%s", (posting['key'],)).fetchone()
    assert 'employer_hq_country' not in assessment['input']['posting']
    conn.execute("UPDATE assessments SET state='complete' WHERE version=%s", (assessment['version'],))
    assert not version_posting(conn, posting, profile, 'manual', run)


def test_workspace_startup_preserves_saved_search_preferences(disposable_database, profile):
    from rolewatch import store

    store.initialize()
    criteria = {"titles": ["Senior Data Scientist"], "avoid": [],
                "skills": ["Senior hands-on data product engineering, including production pipelines and predictive models",
                           "Custom data contracts"]}
    with store.db() as conn:
        store.save_profile(conn, {**profile, "criteria": criteria})

    store.initialize()

    with store.db() as conn:
        assert store.profile_data(conn)["criteria"] == criteria

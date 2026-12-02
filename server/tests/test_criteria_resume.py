import os

import pytest

from rolewatch.criteria import SearchCriteria, migrate_work_criteria, criteria_from
from rolewatch.resume import ResumeImport, merge, preview, profile_facts, statements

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


def test_saved_criteria_replace_the_defaults():
    assert criteria_from(PROFILE) == SearchCriteria().model_dump()
    desired = SearchCriteria(titles=[" Staff Data Engineer ", "staff data engineer", "AI Architect"],
                             skills=["MCP", "Agent evaluation"], avoid=[], salary_reference=150000, salary_preferred=185000)
    data = {**PROFILE, "criteria": desired.model_dump()}
    assert criteria_from(data)["titles"] == ["Staff Data Engineer", "AI Architect"]
    assert criteria_from(data)["avoid"] == [] and criteria_from(data)["salary_reference"] == 150000
    # A profile saved before a field existed picks up that field's default.
    assert criteria_from({"criteria": {"titles": ["AI Architect"]}})["avoid"] == SearchCriteria().avoid
    # Criteria saved before wanted work was required still load.
    assert criteria_from({"criteria": {"titles": ["AI Architect"], "skills": []}})["skills"] == []
    with pytest.raises(ValueError, match="at least the reference"):
        SearchCriteria(salary_reference=200000, salary_preferred=150000)


def test_work_authorizations_allow_every_valid_country():
    from rolewatch.collector import _COUNTRIES

    countries = list(_COUNTRIES["names"])
    assert len(countries) > 20
    assert SearchCriteria(authorized=[*countries, countries[0]]).authorized == countries


def test_imported_experience_leaves_search_targets_for_review():
    request = ResumeImport(filename="resume.txt", candidates=[
        {"source": EVIDENCE[0], "text": EVIDENCE[0]},
    ], skills=["Rust"])
    saved = merge(PROFILE, request, "today")
    assert criteria_from(saved)["skills"] == []
    assert criteria_from({**saved, "criteria": {"skills": ["Own data governance"]}})["skills"] == ["Own data governance"]


def test_resume_builder_imports_past_roles_and_explicit_languages():
    proposed = preview(PROFILE, TEXT + "\nLanguages: English (fluent), Portuguese, Python\n", "resume.txt")
    assert proposed["work_history"][0]["title"] == "Staff Engineer"
    assert proposed["languages"] == ["English", "Portuguese"]
    saved = merge(PROFILE, ResumeImport(filename="resume.txt", candidates=[],
                                        languages=proposed["languages"], skills=[]), "today")
    assert saved["languages"] == ["english", "portuguese"]
    assert criteria_from(saved)["titles"] == []


def test_resume_preserves_literal_work_statements_and_skips_skills_lists():
    assert statements(TEXT) == EVIDENCE
    proposed = preview(PROFILE, TEXT, "private/folder/resume.pdf")
    assert proposed["filename"] == "resume.pdf"
    assert proposed["retired"] == []
    assert proposed["candidates"][0]["source"] == EVIDENCE[0]


def test_model_resume_preview_proposes_grounded_portuguese_experience_and_unlisted_skills(monkeypatch):
    from rolewatch import resume

    text = "Experiência\nLiderei a migração da plataforma de dados para ClickHouse com replicação."
    source = "Liderei a migração da plataforma de dados para ClickHouse com replicação."
    class Model:
        def invoke(self, messages):
            assert messages[1][1] == text
            return {"experience": [source], "skills": [{"name": "ClickHouse", "source": "ClickHouse"}]}

    monkeypatch.setenv("ROLEWATCH_MODEL", "mock")
    monkeypatch.setattr(resume, "resume_reader", lambda _: Model())
    proposed = preview(PROFILE, text, "curriculo.txt")
    assert proposed["candidates"][0]["source"] == source
    assert proposed["skills"] == ["ClickHouse"]
    assert PROFILE["facts"] == [{"id": "manual", "text": "Led a data modeling project."}]


@pytest.mark.parametrize("finding", [
    {"experience": ["Fabricated a production platform migration."], "skills": []},
    {"experience": [], "skills": [{"name": "Kubernetes", "source": "ClickHouse"}]},
    {"experience": [], "skills": [{"name": "Click", "source": "ClickHouse"}]},
])
def test_resume_preview_rejects_unsupported_model_suggestions(monkeypatch, finding):
    from rolewatch import resume

    class Model:
        def invoke(self, _messages):
            return finding

    monkeypatch.setenv("ROLEWATCH_MODEL", "mock")
    monkeypatch.setattr(resume, "resume_reader", lambda _: Model())
    with pytest.raises(ValueError, match="résumé"):
        preview(PROFILE, "Experiência\nLiderei migração usando ClickHouse para relatórios.", "cv.txt")


def test_resume_preview_reports_model_failure(monkeypatch):
    from fastapi.testclient import TestClient
    from rolewatch import api

    def unavailable(_text, _name):
        raise RuntimeError("Résumé analysis is unavailable. Try again.")

    monkeypatch.setattr(api, "preview_resume", unavailable)
    response = TestClient(api.app).post("/api/profile/resume/preview", json={"text": "Liderei uma migração de dados."})
    assert response.status_code == 503
    assert response.json()["detail"] == "Résumé analysis is unavailable. Try again."


def test_model_resume_reimport_keeps_existing_statements_still_present(monkeypatch):
    from rolewatch import resume

    source = "Liderei a migração da plataforma de dados para ClickHouse com replicação."
    saved = merge(PROFILE, ResumeImport(candidates=[{"source": source, "text": source}], skills=["ClickHouse"]), "today")
    class Model:
        def invoke(self, _messages):
            return {"experience": [], "skills": []}

    monkeypatch.setenv("ROLEWATCH_MODEL", "mock")
    monkeypatch.setattr(resume, "resume_reader", lambda _: Model())
    proposed = preview(saved, "Experiência\n" + source, "cv.txt")
    assert [item["source"] for item in proposed["candidates"]] == [source]
    assert proposed["skills"] == ["ClickHouse"]
    assert proposed["retired"] == []


def test_model_resume_preview_preserves_structured_profile_records(monkeypatch):
    from rolewatch import resume

    text = ("Work History\nStaff Engineer\nExample Co 2020 – Present\n"
            "• Built production data pipelines with ClickHouse for analytics.\n"
            "Skills\nClickHouse\nEducation\nExample University\nBSc Computer Science")
    class Model:
        def invoke(self, _messages):
            return {"experience": ["Built production data pipelines with ClickHouse for analytics."],
                    "skills": [{"name": "ClickHouse", "source": "ClickHouse"}]}

    monkeypatch.setenv("ROLEWATCH_MODEL", "mock")
    monkeypatch.setattr(resume, "resume_reader", lambda _: Model())
    proposed = preview(PROFILE, text, "cv.txt")
    assert proposed["work_history"][0]["title"] == "Staff Engineer"
    assert proposed["work_history"][0]["responsibilities"] == ["Built production data pipelines with ClickHouse for analytics."]
    assert proposed["education"][0]["organization"] == "Example University"
    assert proposed["skills"] == ["ClickHouse"]
    assert proposed["unassigned_candidates"] == []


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
        credential = {"id": "cert-example", "name": "Cloud Architecture", "organization": "Example Institute"}
        qualified = client.put("/api/profile", json={**saved, "certifications": [credential]}).json()
        qualification, = [fact for fact in qualified["facts"] if fact["id"].startswith("credential-")]
        assert qualification["text"] == "Certification: Cloud Architecture · Example Institute"
        assert qualification in client.get("/api/profile").json()["facts"]
        assert client.put("/api/profile", json={**qualified, "certifications": []}).json()["facts"] == saved["facts"]

    embedded = []
    base = retrieval.local_embedding
    monkeypatch.setattr(retrieval, "local_embedding", lambda text: embedded.append(text) or base(text))
    with db() as conn:
        assert qualification in retrieval.retrieve(conn, [qualification], "Cloud Architecture", "manual")
        embedded.clear()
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
                   'salary_usd_max': None, 'required_languages': [], 'raw': {'employmentType': 'PART_TIME'}}
        run = enqueue_run(conn, 'live')
        assert version_posting(conn, posting, profile, 'manual', run)
        job_id = digest(posting['key'])[:24]
        record_presence(conn, 'criteria-fixture', [job_id])
        conn.execute('UPDATE profile SET data=%s', (__import__('psycopg').types.json.Jsonb(profile),))
        before = conn.execute('SELECT current_version FROM jobs WHERE id=%s', (job_id,)).fetchone()['current_version']
        response = TestClient(api.app).put('/api/criteria', json={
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
        conn.rollback()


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
            conn.execute("UPDATE assessments SET state='complete',result=%s WHERE job_id=%s", (Jsonb({'outcome': 'plausible', 'location_scope': 'brazil', 'employer_hq_country': {'foreign': 'PT', 'local': 'BR'}.get(name)}), job_id))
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


def test_matching_migration_preserves_custom_briefs_and_drops_only_shipped_tangent():
    custom = {"titles": ["Senior Data Scientist"], "skills": ["Data platform architecture"], "avoid": []}
    assert migrate_work_criteria(custom) == custom
    shipped = {**custom, "skills": ["Senior hands-on data product engineering, including production pipelines and predictive models",
                                   "Custom data contracts"]}
    corrected = migrate_work_criteria(shipped)
    assert corrected["titles"] == [] and corrected["avoid"] == []
    assert "Custom data contracts" in corrected["skills"]
    assert all("predictive" not in work for work in corrected["skills"])
    assert migrate_work_criteria(corrected) == corrected


def test_structured_resume_import_projects_and_updates_work():
    text = '''Skills\nPython, Apache Flink, SQL\nExperience\nStaff Engineer | Example Company | 2020 - 2024\n• Built production retrieval services and\n  shipped a hybrid search API.\nEducation\nBSc Computer Science | Example University | 2015 - 2019\nCertifications\nCloud Certificate | Example Institute | 2020\n'''
    result = preview(PROFILE, text, 'cv.txt')
    assert result['work_history'][0]['company'] == 'Example Company'
    assert result['work_history'][0]['responsibilities'] == [EVIDENCE[0]]
    assert result['education'][0]['name'] == 'BSc Computer Science'
    assert result['certifications'][0]['organization'] == 'Example Institute'
    assert 'Apache Flink' in result['skills']
    assert result['unassigned_candidates'] == []
    request = ResumeImport(filename='cv.txt', candidates=[], skills=result['skills'],
                           work_history=result['work_history'], education=result['education'],
                           certifications=result['certifications'])
    saved = merge(PROFILE, request, 'today')
    assert any(f['id'].startswith('work-') and EVIDENCE[0] in f['text'] for f in saved['facts'])
    assert {f['text'] for f in saved['facts'] if f['id'].startswith('credential-')} == {
        'Education: BSc Computer Science · Example University', 'Certification: Cloud Certificate · Example Institute'
    }
    assert criteria_from(saved)['skills'] == []
    assert criteria_from({**saved, 'criteria': {'skills': ['Custom work']}})['skills'] == ['Custom work']
    assert merge(saved, request, 'tomorrow')['facts'] == saved['facts']


def test_reimport_retains_edited_and_manual_structured_rows():
    parsed = preview(PROFILE, TEXT, 'cv.txt')
    request = ResumeImport(filename='cv.txt', candidates=[], skills=[], **{key: parsed[key] for key in ('work_history', 'education', 'certifications')})
    saved = merge(PROFILE, request, 'today')
    saved['work_history'][0]['title'] = 'Corrected title'
    saved['work_history'][0]['responsibilities'] = ['Edited responsibility for the role.']
    saved['education'] = [{'id': 'manual-ed', 'name': 'Manual degree', 'organization': '', 'period': ''}]
    saved['certifications'] = [{'id': 'manual-cert', 'name': 'Manual certificate', 'organization': '', 'period': ''}]
    updated = merge(saved, request, 'tomorrow')
    assert updated['work_history'][0]['title'] == 'Corrected title'
    assert saved['education'][0] in updated['education']
    assert len(updated['education']) == 2
    assert updated['certifications'] == saved['certifications']
    assert any(f['text'] == 'Edited responsibility for the role.' for f in updated['facts'])
    assert all(f['text'] != EVIDENCE[0] for f in updated['facts'])
    assert len(updated['work_history']) == 1


def test_reimport_refreshes_unchanged_work_and_its_matching_evidence():
    parsed = preview(PROFILE, TEXT, 'cv.txt')
    role = parsed['work_history'][0]
    imported = merge(PROFILE, ResumeImport(filename='cv.txt', candidates=[], work_history=[role]), 'today')
    responsibility = 'Developed and maintained production search APIs.'
    revised = {**role, 'responsibilities': [responsibility]}
    updated = merge(imported, ResumeImport(filename='cv.txt', candidates=[], work_history=[revised]), 'tomorrow')
    assert updated['work_history'] == [revised]
    assert [fact['text'] for fact in updated['facts'] if fact['id'].startswith('work-')] == [responsibility]


def test_work_projection_rejects_extra_responsibilities_instead_of_ignoring_them():
    facts = [{"id": f"skill-{index}", "text": f"Skill: Fixture {index}"} for index in range(79)]
    role = {"id": "example", "responsibilities": ["Built the first service.", "Built the second service."]}
    assert len(profile_facts({"facts": facts, "work_history": [{**role, "responsibilities": role["responsibilities"][:1]}]})) == 80
    with pytest.raises(ValueError, match="80 skills and experience"):
        profile_facts({"facts": facts, "work_history": [role]})


def test_pdf_ligatures_do_not_hide_section_headings():
    result = preview(PROFILE, "Education\nExample University\nBSc Computer Science\nCertiﬁcations\nAWS Solutions Architect", "resume.pdf")
    assert [record["name"] for record in result["education"]] == ["BSc Computer Science"]
    assert [record["name"] for record in result["certifications"]] == ["AWS Solutions Architect"]


def test_school_before_degree_keeps_degree_date_range():
    result = preview(PROFILE, 'Education\nExample University\nBSc Computer Science | 2015 - 2019', 'cv.txt')
    assert [(row['name'], row['organization'], row['period']) for row in result['education']] == [
        ('BSc Computer Science', 'Example University', '2015 - 2019')
    ]


def test_resume_parses_company_location_and_complete_date_ranges():
    text = '''Experience
Staff Engineer
Kilo Code, Remote 2025-12 – Present
• Built production retrieval services for teams.
Education
BSc Forestry
Institute of Forestry Defense, Brazil 2011-07 – 2020-11
Languages
English, Portuguese

Career direction
Build systems that help teams.
'''
    result = preview(PROFILE, text, 'cv.txt')
    role = result['work_history'][0]
    assert (role['company'], role['location'], role['period']) == ('Kilo Code', 'Remote', '2025-12 – Present')
    education = result['education'][0]
    assert (education['name'], education['organization'], education['period']) == ('BSc Forestry', 'Institute of Forestry Defense, Brazil', '2011-07 – 2020-11')
    assert result['languages'] == ['English', 'Portuguese']
    inline = preview(PROFILE, 'Experience\nStaff Engineer | Kilo Code, Remote 2025-12 – Present\nLanguages\nEnglish\ndirection', 'cv.txt')
    role = inline['work_history'][0]
    assert (role['company'], role['location'], role['period']) == ('Kilo Code', 'Remote', '2025-12 – Present')
    city = preview(PROFILE, 'Experience\nStaff Engineer\nExample, Inc., São Paulo, Brazil Jan 2022 – Present', 'cv.txt')
    role = city['work_history'][0]
    assert (role['company'], role['location'], role['period']) == ('Example, Inc.', 'São Paulo, Brazil', 'Jan 2022 – Present')
    assert inline['languages'] == ['English']


def test_normalize_old_imports_preserves_ids_and_edited_records():
    from copy import deepcopy
    from rolewatch.resume import normalize_imported_fields
    from rolewatch.store import digest
    def old_id(section, *fields):
        return section + '-' + digest('\0'.join(value.casefold() for value in fields))[:24]
    role = {'title': 'Engineer', 'company': '', 'period': 'Kilo Code, Remote 2025-12 – Present', 'responsibilities': ['Edited responsibility']}
    role['id'] = old_id('work_history', role['title'], role['company'], role['period'])
    edited = {**role, 'id': 'manual', 'period': 'Other, Remote 2020 – 2022'}
    education = {'name': 'BSc Forestry 2011-07', 'organization': 'Institute', 'period': '2020-11'}
    education['id'] = old_id('education', education['name'], education['organization'], education['period'])
    original = {'work_history': [role, edited], 'education': [education], 'languages': ['direction', 'english'], 'resume': {'filename': 'cv.txt'}}
    before = deepcopy(original)
    result = normalize_imported_fields(original)
    assert original == before
    assert result['work_history'][0] == {**role, 'company': 'Kilo Code', 'location': 'Remote', 'period': '2025-12 – Present'}
    assert result['work_history'][1] == edited
    assert result['education'][0] == {**education, 'name': 'BSc Forestry', 'period': '2011-07 – 2020-11'}
    assert result['languages'] == ['english']
    assert normalize_imported_fields({'languages': ['direction']})['languages'] == ['direction']
    assert normalize_imported_fields(result) == result

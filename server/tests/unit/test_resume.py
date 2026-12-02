import pytest

from rolewatch.criteria import criteria_from
from rolewatch.resume import ResumeImport, merge, preview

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


@pytest.fixture(autouse=True)
def default_resume_model(monkeypatch):
    from rolewatch import resume
    class Model:
        def invoke(self, messages):
            text = messages[1][1]
            if text == 'Skills\nPython, SQL':
                return {'skills': ['Python', 'SQL']}
            if 'Apache Flink' in text:
                return {'skills': ['Python', 'Apache Flink', 'SQL'],
                    'work_history': [{'title': 'Staff Engineer', 'company': 'Example Company', 'period': '2020 - 2024', 'responsibilities': [EVIDENCE[0]]}],
                    'education': [{'name': 'BSc Computer Science', 'organization': 'Example University', 'period': '2015 - 2019'}],
                    'certifications': [{'name': 'Cloud Certificate', 'organization': 'Example Institute', 'period': '2020'}]}
            return {'experience': EVIDENCE, 'skills': ['Rust'],
                    'work_history': [{'title': 'Staff Engineer', 'company': 'Example Company'}],
                    'languages': ['English', 'Portuguese'] if 'Portuguese' in text else []}
    monkeypatch.setenv('ROLEWATCH_MODEL', 'fixture')
    monkeypatch.setattr(resume, 'resume_reader', lambda _: Model())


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




def test_model_resume_preview_proposes_grounded_portuguese_experience_and_unlisted_skills(monkeypatch):
    from rolewatch import resume

    text = "Experiência\nLiderei a migração da plataforma de dados para ClickHouse com replicação."
    source = "Liderei a migração da plataforma de dados para ClickHouse com replicação."
    class Model:
        def invoke(self, messages):
            assert messages[1][1] == text
            return {"experience": [source], "skills": ["ClickHouse"]}

    monkeypatch.setenv("ROLEWATCH_MODEL", "mock")
    monkeypatch.setattr(resume, "resume_reader", lambda _: Model())
    proposed = preview(PROFILE, text, "curriculo.txt")
    assert proposed["candidates"][0]["source"] == source
    assert proposed["skills"] == ["ClickHouse"]
    assert PROFILE["facts"] == [{"id": "manual", "text": "Led a data modeling project."}]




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


def test_resume_skills_are_reviewable_matching_facts_and_refresh_preserves_manual():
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


def test_resume_preview_marks_saved_unchanged_experience_removed_if_deselected():
    original = ResumeImport(filename='cv.pdf', candidates=[{'source': EVIDENCE[0], 'text': EVIDENCE[0]}, {'source': EVIDENCE[1], 'text': 'Edited experience statement.'}])
    saved = merge(PROFILE, original, 'today')
    candidates = preview(saved, TEXT, 'cv.pdf')['candidates']
    assert candidates[0]['retire_on_deselect'] == EVIDENCE[0]
    assert candidates[1]['retire_on_deselect'] is None
    assert not preview(PROFILE, TEXT, 'cv.pdf')['candidates'][0]['retire_on_deselect']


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
    parsed = {'work_history': [{'id': 'work_history-example', 'title': 'Staff Engineer', 'company': 'Example Company', 'location': '', 'period': '', 'responsibilities': EVIDENCE}], 'education': [{'id': 'education-example', 'name': 'Technical course', 'organization': 'Example University', 'period': ''}], 'certifications': []}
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
    parsed = {'work_history': [{'id': 'work_history-example', 'title': 'Staff Engineer', 'company': 'Example Company', 'location': '', 'period': '', 'responsibilities': EVIDENCE}], 'education': [], 'certifications': []}
    role = parsed['work_history'][0]
    imported = merge(PROFILE, ResumeImport(filename='cv.txt', candidates=[], work_history=[role]), 'today')
    responsibility = 'Developed and maintained production search APIs.'
    revised = {**role, 'responsibilities': [responsibility]}
    updated = merge(imported, ResumeImport(filename='cv.txt', candidates=[], work_history=[revised]), 'tomorrow')
    assert updated['work_history'] == [revised]
    assert [fact['text'] for fact in updated['facts'] if fact['id'].startswith('work-')] == ['Work: Staff Engineer · Example Company', responsibility]


def test_imported_profile_accepts_more_than_eighty_facts():
    from rolewatch.api import Profile

    skills = [f"Tool {index}" for index in range(79)]
    roles = [{"id": "example", "responsibilities": EVIDENCE}]
    request = ResumeImport(candidates=[], skills=skills, work_history=roles)
    saved = Profile.model_validate(merge(PROFILE, request, "today"))
    expected = [PROFILE["facts"][0]["text"]] + [f"Skill: {skill}" for skill in skills] + EVIDENCE
    assert [fact.text for fact in saved.facts] == expected










def test_model_import_grounds_each_field_and_keeps_valid_portuguese_nursing_records(monkeypatch):
    from rolewatch import resume

    text = ('Enfermeira Registrada | Hospital Central | 2020 - 2024\n'
            'Coordenei o cuidado de pacientes em terapia intensiva.\n'
            'Educação: Enfermagem | Universidade Federal\n'
            'Certificação: Suporte Avançado de Vida | Conselho de Enfermagem\n'
            'Idiomas: Português\nHabilidades: Node.js, triagem\n'
            'Treinei equipes multidisciplinares no atendimento.')

    class Model:
        def invoke(self, _messages):
            return {'work_history': [{'title': 'Enfermeira Registrada', 'company': 'Hospital Central',
                    'location': 'Mars', 'period': '2020 - 2024',
                    'responsibilities': ['Coordenei o cuidado de pacientes em terapia intensiva.', 'Invented work.']}],
                    'education': [{'name': 'Enfermagem', 'organization': 'Universidade Federal', 'period': ''}],
                    'certifications': [{'name': 'Suporte Avançado de Vida', 'organization': 'Conselho de Enfermagem', 'period': ''}],
                    'languages': ['Português', 'French'], 'skills': ['NodeJS', 'triagem'],
                    'experience': ['Treinei equipes multidisciplinares no atendimento.']}

    monkeypatch.setenv('ROLEWATCH_MODEL', 'mock')
    monkeypatch.setattr(resume, 'resume_reader', lambda _: Model())
    result = preview(PROFILE, text, 'cv.txt')
    assert result['work_history'][0]['title'] == 'Enfermeira Registrada'
    assert result['work_history'][0]['location'] == ''
    assert result['work_history'][0]['responsibilities'] == ['Coordenei o cuidado de pacientes em terapia intensiva.']
    assert result['education'][0]['name'] == 'Enfermagem'
    assert result['certifications'][0]['name'] == 'Suporte Avançado de Vida'
    assert result['languages'] == ['Português']
    assert result['skills'] == ['triagem']
    assert result['unassigned_candidates'][0]['source'] == 'Treinei equipes multidisciplinares no atendimento.'


def test_profile_facts_include_saved_work_history_details():
    from rolewatch.resume import profile_facts
    profile = {**PROFILE, 'work_history': [{'id': 'old', 'title': 'Registered Nurse',
        'company': 'Central Hospital', 'location': 'Boston', 'period': '2020 - 2024',
        'responsibilities': []}]}
    facts = profile_facts(profile)
    assert any(f['text'] == 'Work: Registered Nurse · Central Hospital · Boston · 2020 - 2024'
               and f['id'].startswith('work-') for f in facts)


def test_model_import_accepts_registered_nurse_role(monkeypatch):
    from rolewatch import resume
    class Model:
        def invoke(self, _messages):
            return {'work_history': [{'title': 'Registered Nurse', 'company': 'Central Hospital',
                'responsibilities': ['Provided patient care in the emergency department.']}]}
    monkeypatch.setattr(resume, 'resume_reader', lambda _: Model())
    result = preview(PROFILE, 'Registered Nurse | Central Hospital\nProvided patient care in the emergency department.', 'cv.txt')
    assert result['work_history'][0]['title'] == 'Registered Nurse'
    assert result['work_history'][0]['responsibilities'] == ['Provided patient care in the emergency department.']


def test_resume_preview_requires_configured_model(monkeypatch):
    monkeypatch.delenv('ROLEWATCH_MODEL')
    with pytest.raises(RuntimeError, match='Configure a model'):
        preview(PROFILE, 'Registered Nurse at Central Hospital', 'cv.txt')

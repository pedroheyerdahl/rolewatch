import pytest

from rolewatch.criteria import criteria_from
from rolewatch.resume import ResumeImport, merge, preview, resume_reader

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
            return {'experience': [{'source': entry, 'text': entry} for entry in EVIDENCE], 'skills': ['Rust'],
                    'work_history': [{'title': 'Staff Engineer', 'company': 'Example Company'}],
                    'languages': ['English', 'Portuguese'] if 'Portuguese' in text else []}
    monkeypatch.setenv('ROLEWATCH_MODEL', 'fixture')
    monkeypatch.delenv('ROLEWATCH_RESUME_MODEL', raising=False)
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


def test_model_resume_preview_rewrites_grounded_portuguese_experience_for_search(monkeypatch):
    from rolewatch import resume

    text = "Experiência\nLiderei a migração da plataforma de dados para ClickHouse com replicação."
    source = "Liderei a migração da plataforma de dados para ClickHouse com replicação."
    rewrite = "Led a replicated data platform migration to ClickHouse."
    class Model:
        def invoke(self, messages):
            assert messages[1][1] == text
            return {"experience": [{"source": source, "text": rewrite}], "skills": ["ClickHouse"]}

    monkeypatch.setenv("ROLEWATCH_MODEL", "mock")
    monkeypatch.setattr(resume, "resume_reader", lambda _: Model())
    proposed = preview(PROFILE, text, "curriculo.txt")
    assert proposed["unassigned_candidates"] == [{"source": source, "text": rewrite, "suggested_text": rewrite}]
    assert proposed["skills"] == ["ClickHouse"]
    saved = merge(PROFILE, ResumeImport(candidates=proposed["unassigned_candidates"]), "today")
    assert rewrite in [fact["text"] for fact in saved["facts"]]
    assert saved["resume_evidence"][0]["source"] == source
    assert PROFILE["facts"] == [{"id": "manual", "text": "Led a data modeling project."}]


@pytest.mark.parametrize(("finding", "reason"), [
    ({"experience": [{"source": "Fabricated a production platform migration.",
                      "text": "Led a production platform migration."}], "skills": []}, "source_not_found_count"),
    ({"experience": [{"source": "short", "text": "Led a platform migration."}], "skills": []}, "source_length_count"),
    ({"experience": [{"source": "Liderei migração usando ClickHouse para relatórios.", "text": ""}], "skills": []},
     "rewrite_length_count"),
    ({"experience": [], "skills": ["Kubernetes"]}, "skill_not_found_count"),
    ({"experience": [], "skills": ["Click"]}, "skill_not_found_count"),
    ({"experience": [], "skills": [""]}, "skill_length_count"),
    ({"experience": [], "skills": ["A" * 101]}, "skill_length_count"),
])
def test_resume_preview_keeps_grounded_suggestions_when_some_are_unsupported(monkeypatch, finding, reason):
    from unittest.mock import Mock

    from rolewatch import resume

    source = "Liderei migração usando ClickHouse para relatórios."
    rewrite = "Led a ClickHouse migration for reporting."

    class Model:
        def invoke(self, _messages):
            return {"experience": [{"source": source, "text": rewrite}, *finding["experience"]],
                    "skills": ["ClickHouse", *finding["skills"]]}

    monkeypatch.setenv("ROLEWATCH_MODEL", "mock")
    monkeypatch.setattr(resume, "resume_reader", lambda _: Model())
    warning = Mock()
    monkeypatch.setattr(resume.LOG, "warning", warning)
    proposed = preview(PROFILE, "Experiência\n" + source, "cv.txt")
    assert [(item["source"], item["text"]) for item in proposed["unassigned_candidates"]] == [(source, rewrite)]
    assert proposed["skills"] == ["ClickHouse"]
    warning.assert_called_once_with("resume_suggestions_rejected", extra={reason: 1})


def test_resume_preview_reports_model_failure(monkeypatch):
    from fastapi.testclient import TestClient
    from rolewatch import api

    def unavailable(_text, _name):
        raise RuntimeError("Résumé analysis is unavailable. Try again.")

    monkeypatch.setattr(api, "preview_resume", unavailable)
    response = TestClient(api.app).post("/api/profile/resume/preview",
                                        content="Liderei uma migração de dados.",
                                        headers={"content-type": "text/plain"})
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
    assert [item["source"] for item in proposed["unassigned_candidates"]] == [source]
    assert proposed["skills"] == ["ClickHouse"]


def test_model_resume_preview_rewrites_structured_roles_without_duplicate_experience(monkeypatch):
    from rolewatch import resume

    source = "Built production data pipelines with ClickHouse for analytics."
    unrevised = "Managed a small team supporting customer data products."
    rewrite = "Developed production ClickHouse pipelines for analytics workloads."
    text = ("Work History\nStaff Engineer\nExample Co 2020 – Present\n"
            f"• {source}\n• {unrevised}\n"
            "Skills\nClickHouse\nEducation\nExample University\nBSc Computer Science")
    class Model:
        def invoke(self, _messages):
            return {"experience": [
                {"source": f"• {source}", "text": rewrite},
                {"source": "supporting customer data products.", "text": "Supported customer data products."},
            ],
                "skills": ["ClickHouse"],
                "work_history": [{"title": "Staff Engineer", "company": "Example Co", "period": "2020 – Present",
                                  "responsibilities": [source, unrevised]}],
                "education": [{"name": "BSc Computer Science", "organization": "Example University"}]}

    monkeypatch.setenv("ROLEWATCH_MODEL", "mock")
    from unittest.mock import Mock

    model = Model()
    model.invoke = Mock(wraps=model.invoke)
    monkeypatch.setattr(resume, "resume_reader", lambda _: model)
    proposed = preview(PROFILE, text, "cv.txt")
    model.invoke.assert_called_once()
    role = proposed["work_history"][0]
    assert role["title"] == "Staff Engineer"
    assert role["responsibilities"] == [rewrite, unrevised]
    assert proposed["work_source_quotes"] == {role["id"]: [source]}
    assert proposed["education"][0]["organization"] == "Example University"
    assert proposed["skills"] == ["ClickHouse"]
    assert proposed["unassigned_candidates"] == []
    prior = merge(PROFILE, ResumeImport(candidates=[{"source": source, "text": source}]), "yesterday")
    saved = merge(prior, ResumeImport(candidates=[], work_history=[role], work_source_quotes={role["id"]: [source]}), "today")
    assert {fact["text"] for fact in saved["facts"]} == {
        PROFILE["facts"][0]["text"], "Work: Staff Engineer · Example Co · 2020 – Present", rewrite, unrevised,
    }


def test_resume_preview_keeps_standalone_experience_after_many_role_rewrites(monkeypatch):
    from rolewatch import resume

    first_role = [f"Validated records for source system {index}." for index in range(1, 21)]
    second_role = [f"Built reports for department {index}." for index in range(1, 22)]
    project = "Built a volunteer data pipeline for the local food bank."
    text = "\n".join(["Staff Engineer", *first_role, "Data Analyst", *second_role, "Independent Projects", project])

    class Model:
        def invoke(self, _messages):
            return {
                "work_history": [
                    {"title": "Staff Engineer", "responsibilities": first_role},
                    {"title": "Data Analyst", "responsibilities": second_role},
                ],
                "experience": [
                    {"source": source, "text": source} for source in [*first_role, *second_role, project]
                ],
            }

    monkeypatch.setattr(resume, "resume_reader", lambda _: Model())
    draft = preview(PROFILE, text, "cv.txt")
    assert [candidate["source"] for candidate in draft["unassigned_candidates"]] == [project]
    assert [role["responsibilities"] for role in draft["work_history"]] == [first_role, second_role]


def test_model_resume_rewrites_a_complete_sentence_within_a_longer_responsibility(monkeypatch):
    from rolewatch import resume

    source = "Led the move to ClickHouse for several workloads, e.g. reporting and analytics."
    second = "Coordinated schema cutover with the reporting team."
    rewrite = "Led a data platform migration to ClickHouse"

    class Model:
        def invoke(self, _messages):
            return {
                "experience": [{"source": source, "text": rewrite}],
                "work_history": [{"title": "Staff Engineer", "company": "Example Co",
                                  "responsibilities": [f"{source} {second}"]}],
            }

    monkeypatch.setenv("ROLEWATCH_MODEL", "mock")
    monkeypatch.setattr(resume, "resume_reader", lambda _: Model())
    proposed = preview(PROFILE, f"Work History\nStaff Engineer | Example Co\n• {source} {second}", "cv.txt")
    role = proposed["work_history"][0]
    assert role["responsibilities"] == [f"{rewrite}. {second}"]
    assert proposed["work_source_quotes"] == {role["id"]: [f"{source} {second}"]}
    assert proposed["unassigned_candidates"] == []


@pytest.mark.parametrize("edited", [False, True])
def test_regrouping_full_responsibility_with_partial_rewrite(monkeypatch, edited):
    from rolewatch import resume

    first = "Built reporting pipelines using ClickHouse."
    second = "Coordinated rollout with the analytics team."
    source = f"{first} {second}"
    rewrite = "Developed ClickHouse reporting pipelines."
    saved_text = "My corrected account of the work." if edited else source
    prior = merge(PROFILE, ResumeImport(candidates=[{"source": source, "text": saved_text}]), "yesterday")

    class Model:
        def invoke(self, _messages):
            return {
                "experience": [{"source": first, "text": rewrite}],
                "work_history": [{"title": "Staff Engineer", "company": "Example Co",
                                  "responsibilities": [source]}],
            }

    monkeypatch.setenv("ROLEWATCH_MODEL", "mock")
    monkeypatch.setattr(resume, "resume_reader", lambda _: Model())
    proposed = preview(prior, f"Work History\nStaff Engineer | Example Co\n• {source}", "cv.txt")
    role = proposed["work_history"][0]
    assert source in proposed["work_source_quotes"][role["id"]]
    saved = merge(prior, ResumeImport(candidates=[], work_history=[role],
                                     work_source_quotes=proposed["work_source_quotes"]), "today")
    assert (saved_text in [fact["text"] for fact in saved["facts"]]) is edited
    assert role["responsibilities"][0] in [fact["text"] for fact in saved["facts"]]


def test_import_limits_original_responsibilities_per_role():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        ResumeImport(candidates=[], work_source_quotes={"role": ["Original work."] * 41})


def test_regrouping_does_not_remove_evidence_if_existing_role_is_preserved():
    source = "Built reporting pipelines using ClickHouse."
    role = {"id": "work_history-example", "title": "Engineer", "company": "Example",
            "responsibilities": ["Edited saved role responsibility."]}
    prior = merge(PROFILE, ResumeImport(candidates=[{"source": source, "text": source}]), "yesterday")
    prior["work_history"] = [role]
    proposed = {**role, "responsibilities": ["Developed ClickHouse reporting pipelines."]}
    saved = merge(prior, ResumeImport(candidates=[], work_history=[proposed],
                                     work_source_quotes={role["id"]: [source]}), "today")
    assert saved["work_history"] == [role]
    assert source in [fact["text"] for fact in saved["facts"]]


@pytest.mark.parametrize("edited", [False, True])
@pytest.mark.parametrize("repeated", [False, True])
def test_regrouping_a_previous_resume_rewrite_preserves_only_user_edits(edited, repeated):
    source = "Liderei a migração para ClickHouse com replicação."
    first_rewrite = "Led a replicated ClickHouse migration."
    approved = "Led ClickHouse replication through the migration." if edited else first_rewrite
    original = merge(PROFILE, ResumeImport(candidates=[
        {"source": source, "text": approved, "suggested_text": first_rewrite},
    ]), "yesterday")
    if repeated:
        original = merge(original, ResumeImport(work_history=[], candidates=[
            {"source": source, "text": approved, "suggested_text": first_rewrite},
        ]), "yesterday")
    second_rewrite = "Led the migration to a replicated ClickHouse deployment."
    role = {"id": "work_history-test", "title": "Data Engineer", "responsibilities": [second_rewrite]}
    saved = merge(original, ResumeImport(candidates=[], work_source_quotes={role["id"]: [source]}, work_history=[role]), "today")
    assert second_rewrite in {fact["text"] for fact in saved["facts"]}
    assert (approved in {fact["text"] for fact in saved["facts"]}) is edited


def test_resume_reimport_keeps_corrections_and_manual_facts():
    corrected = "Owned the retrieval API and shipped hybrid search."
    first = ResumeImport(filename="first.pdf", candidates=[
        {"source": EVIDENCE[0], "text": corrected}, {"source": EVIDENCE[1], "text": EVIDENCE[1]},
    ])
    saved = merge(PROFILE, first, "today")
    previewed = preview(saved, TEXT, "first.pdf")
    assert previewed["unassigned_candidates"][0]["text"] == corrected
    updated = merge(saved, first, "today")
    assert saved["facts"] == updated["facts"]
    revision = ResumeImport(filename="next.pdf", candidates=[
        {"source": "Owned the technical design of observability tools.", "text": "Owned the technical design of observability tools."},
    ])
    revised = merge(saved, revision, "tomorrow")
    assert {row["text"] for row in revised["facts"]} == {
        PROFILE["facts"][0]["text"], corrected, EVIDENCE[1], revision.candidates[0].text,
    }


@pytest.mark.parametrize("original", [
    {"id": "manual", "text": EVIDENCE[0]},
    {"id": "cv-kilo-example", "text": "At Kilo Code: " + EVIDENCE[0]},
], ids=["manual", "legacy-cv"])
def test_resume_import_does_not_duplicate_existing_experience(original):
    profile = {**PROFILE, "facts": [original]}
    row = preview(profile, TEXT, "cv.pdf")["unassigned_candidates"][0]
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


def test_docx_reader_preserves_tabs_and_line_breaks():
    from io import BytesIO
    from zipfile import ZipFile
    from rolewatch.resume import docx_text

    data = BytesIO()
    with ZipFile(data, "w") as doc:
        doc.writestr("word/document.xml", """
            <w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
              <w:body><w:p>
                <w:r><w:t>Staff Engineer</w:t><w:tab/><w:t>2020 – 2024</w:t><w:br/></w:r>
                <w:r><w:t>Example Company</w:t></w:r>
              </w:p></w:body>
            </w:document>
        """)
    assert docx_text(data.getvalue()) == "Staff Engineer\t2020 – 2024\nExample Company"


def test_structured_resume_import_projects_and_updates_work():
    text = '''Skills\nPython, Apache Flink, SQL\nExperience\nStaff Engineer | Example Company | 2020 - 2024\n• Built production retrieval services and\n  shipped a hybrid search API.\nEducation\nBSc Computer Science | Example University | 2015 - 2019\nCertifications\nCloud Certificate | Example Institute | 2020\n'''
    result = preview(PROFILE, text, 'cv.txt')
    assert result['work_history'][0]['company'] == 'Example Company'
    assert result['work_history'][0]['responsibilities'] == [EVIDENCE[0]]
    assert result['education'][0]['name'] == 'BSc Computer Science'
    assert result['certifications'][0]['organization'] == 'Example Institute'
    assert 'Apache Flink' in result['skills']
    assert result['unassigned_candidates'] == []
    assert 'candidates' not in result and 'retired' not in result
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
                    'experience': [{'source': 'Treinei equipes multidisciplinares no atendimento.',
                                    'text': 'Trained multidisciplinary care teams.'}]}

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
    with pytest.raises(RuntimeError, match='add your experience manually in Profile'):
        preview(PROFILE, 'Registered Nurse at Central Hospital', 'cv.txt')


@pytest.mark.parametrize(("override", "expected_model", "options"), [
    (" ", "fixture", {}),
    ("openai:gpt-6-luna", "openai:gpt-6-luna", {"reasoning_effort": "none"}),
])
def test_resume_preview_selects_the_configured_draft_model(monkeypatch, override, expected_model, options):
    from rolewatch import resume

    class Model:
        def with_structured_output(self, schema):
            assert schema is resume.ResumeSuggestions
            return self

        def invoke(self, _messages):
            return {"skills": ["SQL"]}

    def connect(name, **kwargs):
        assert name == expected_model
        assert kwargs == {"timeout": 40, "max_retries": 0, **options}
        return Model()

    monkeypatch.setenv("ROLEWATCH_RESUME_MODEL", override)
    monkeypatch.setattr(resume, "resume_reader", resume_reader.__wrapped__)
    monkeypatch.setattr(resume, "init_chat_model", connect)
    assert preview(PROFILE, "Skills: SQL", "cv.txt")["skills"] == ["SQL"]

import json
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from rolewatch import api, config, paid_usage
from rolewatch.criteria import criteria_from
from rolewatch.resume import ResumeImport, SearchTargetSuggestions, merge, preview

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


def stub_resume_model(monkeypatch, **suggestions):
    from rolewatch import resume

    monkeypatch.setattr(resume, "structured_model", lambda *_args, **_kwargs: SimpleNamespace(invoke=lambda _: suggestions))


def test_resume_builder_imports_past_roles_and_explicit_languages(monkeypatch):
    stub_resume_model(monkeypatch, work_history=[{"title": "Staff Engineer", "company": "Example Company"}],
                       languages=["English (fluent)", "english", "Portuguese", "Chinese – Cantonese"])
    proposed = preview(PROFILE, TEXT + "\nLanguages: English (fluent), Portuguese, Chinese – Cantonese\n", "resume.txt")
    assert proposed["work_history"][0]["title"] == "Staff Engineer"
    assert proposed["languages"] == ["English", "Portuguese", "Chinese – Cantonese"]
    saved = merge(PROFILE, ResumeImport(languages=[*proposed["languages"], "Portuguese (native)"]), "today")
    assert saved["languages"] == ["chinese – cantonese", "english", "portuguese"]
    assert criteria_from(saved)["titles"] == []


@pytest.mark.parametrize(("responsibilities", "skills", "reason"), [
    ([{"source": "Fabricated a production platform migration.",
       "rewrite": "Led a production platform migration."}], [], "source_not_found_count"),
    ([{"source": "Led", "rewrite": "Led a platform migration."}], [], "source_length_count"),
    ([], ["Kubernetes"], "skill_not_found_count"),
    ([], ["Click"], "skill_not_found_count"),
    ([], [""], "skill_length_count"),
    ([], ["A" * 101], "skill_length_count"),
])
def test_resume_preview_keeps_grounded_suggestions_when_some_are_unsupported(monkeypatch, responsibilities, skills, reason):
    from unittest.mock import Mock

    from rolewatch import resume

    source = "Liderei migração usando ClickHouse para relatórios."
    rewrite = "Led a ClickHouse migration for reporting."

    stub_resume_model(monkeypatch, work_history=[{"title": "Engenheiro de Dados",
                       "responsibilities": [{"source": f"• {source}", "rewrite": rewrite}, *responsibilities]}],
                       skills=["ClickHouse", *skills])
    event = Mock()
    monkeypatch.setattr(resume, "event", event)
    proposed = preview(PROFILE, "Experiência\nEngenheiro de Dados\n" + source, "cv.txt")
    role, = proposed["work_history"]
    assert role["responsibilities"] == [rewrite]
    assert proposed["work_source_quotes"] == {role["id"]: [source]}
    assert proposed["skills"] == ["ClickHouse"]
    event.assert_called_once_with("resume_suggestions_rejected", level="warn", **{reason: 1}, rewrite_length_count=None)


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


@pytest.mark.parametrize(("content_type", "content", "status", "detail"), [
    ("image/png", b"x", 415, "Choose a PDF"),
    ("text/plain", b"x" * (5 * 1024 * 1024 + 1), 413, "5 MB or smaller"),
    ("text/plain", "Experiência".encode("latin-1"), 422, "UTF-8 encoding"),
], ids=["unsupported-type", "too-large", "not-utf-8"])
def test_resume_preview_refuses_files_it_cannot_read(content_type, content, status, detail):
    from fastapi.testclient import TestClient
    from rolewatch import api

    response = TestClient(api.app).post("/api/profile/resume/preview", content=content,
                                        headers={"content-type": content_type})
    assert response.status_code == status and detail in response.json()["detail"]


def pdf(pages=1, *, password=None):
    from io import BytesIO
    from pypdf import PdfWriter

    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(612, 792)
    if password:
        writer.encrypt(password)
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


@pytest.mark.parametrize(("content", "error"), [
    (b"PK not a pdf", "not a valid PDF"),
    (b"%PDF-1.7 truncated", "Could not read this PDF"),
    (pdf(password="secret"), "unlocked PDF of up to 12 pages"),
    (pdf(13), "unlocked PDF of up to 12 pages"),
    (pdf(), "no selectable text"),
], ids=["bad-header", "unreadable", "encrypted", "thirteen-pages", "no-text"])
def test_pdf_text_refuses_pdfs_it_cannot_read(content, error):
    from rolewatch.resume import pdf_text

    with pytest.raises(ValueError, match=error):
        pdf_text(content)


def test_resume_preview_keeps_responsibilities_across_roles(monkeypatch):
    first_role = [f"Validated records for source system {index}." for index in range(1, 21)]
    second_role = [f"Built reports for department {index}." for index in range(1, 22)]
    text = "\n".join(["Staff Engineer", *first_role, "Data Analyst", *second_role])

    stub_resume_model(monkeypatch, work_history=[
        {"title": "Staff Engineer", "responsibilities": [{"source": bullet} for bullet in first_role]},
        {"title": "Data Analyst", "responsibilities": [{"source": bullet} for bullet in second_role]},
    ])
    draft = preview(PROFILE, text, "cv.txt")
    assert [role["responsibilities"] for role in draft["work_history"]] == [first_role, second_role]


@pytest.mark.parametrize("rewrite", [None, "", pytest.param("A" * 2001, id="too-long")])
def test_resume_preview_keeps_source_when_rewrite_is_unavailable_or_invalid(monkeypatch, rewrite):
    source = "Led the move to ClickHouse for reporting and analytics."
    stub_resume_model(monkeypatch, work_history=[{"title": "Staff Engineer", "company": "Example Co",
                       "responsibilities": [{"source": source, "rewrite": rewrite}]}])
    proposed = preview(PROFILE, f"Work History\nStaff Engineer | Example Co\n• {source}", "cv.txt")
    role = proposed["work_history"][0]
    assert role["responsibilities"] == [source]
    assert proposed["work_source_quotes"] == {}


def test_resume_skills_are_reviewable_matching_facts_and_refresh_preserves_manual(monkeypatch):
    stub_resume_model(monkeypatch, skills=['Python', 'SQL'])
    proposed = preview(PROFILE, 'Skills\nPython, SQL', 'cv.txt')
    assert proposed['skills'] == ['Python', 'SQL']
    legacy = {'id': 'manual-python', 'text': 'Skill: Python'}
    profile = {**PROFILE, 'facts': [*PROFILE['facts'], legacy]}
    saved = merge(profile, ResumeImport(filename='cv.txt', skills=['Python', 'SQL']), 'today')
    assert {f['text'] for f in saved['facts'] if f['id'].startswith('skill-resume-')} == {'Skill: Python', 'Skill: SQL'}
    assert legacy not in saved['facts']
    saved['facts'].append({'id': 'skill-manual-abc', 'text': 'Skill: Rust'})
    stub_resume_model(monkeypatch, skills=['SQL'])
    assert preview(saved, 'Skills\nPython, SQL', 'new.txt')['skills'] == ['Python', 'SQL']
    refreshed = merge(saved, ResumeImport(filename='new.txt', skills=['SQL']), 'tomorrow')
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


def test_docx_reader_reads_nested_paragraphs_once_and_caps_text():
    from io import BytesIO
    from zipfile import ZipFile
    from rolewatch.resume import MAX_RESUME_TEXT, docx_text

    def document(body):
        data = BytesIO()
        with ZipFile(data, "w") as doc:
            doc.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/'
                         f'wordprocessingml/2006/main"><w:body>{body}</w:body></w:document>')
        return data.getvalue()

    # A text box's paragraph stays its own line inside the paragraph that holds it.
    assert docx_text(document("<w:p><w:t>Skills</w:t><w:r><w:p><w:t>Python</w:t></w:p></w:r><w:t>Experience</w:t>"
                              "</w:p><w:p/><w:p><w:t>Engineer</w:t></w:p>")) == "Skills\nPython\nExperience\n\nEngineer"
    # Before the single pass, 2,000 nested paragraphs copied their text about 2 million times.
    nested = "<w:p><w:t>x</w:t>" * 2_000 + "</w:p>" * 2_000
    assert len(docx_text(document(nested))) == 3_999
    with pytest.raises(ValueError, match="40,000 characters"):
        docx_text(document("<w:p><w:t>" + "x" * MAX_RESUME_TEXT + "</w:t></w:p><w:p><w:t>y</w:t></w:p>"))


def test_structured_resume_import_projects_and_updates_work(monkeypatch):
    text = '''Skills\nPython, Apache Flink, SQL\nExperience\nStaff Engineer | Example Company | 2020 - 2024\n• Built production retrieval services and\n  shipped a hybrid search API.\nEducation\nBSc Computer Science | Example University | 2015 - 2019\nCertifications\nCloud Certificate | Example Institute | 2020\n'''
    stub_resume_model(monkeypatch, skills=['Python', 'Apache Flink', 'SQL'],
                       work_history=[{'title': 'Staff Engineer', 'company': 'Example Company', 'period': '2020 - 2024',
                                      'responsibilities': [{'source': EVIDENCE[0]}]}],
                       education=[{'name': 'BSc Computer Science', 'organization': 'Example University', 'period': '2015 - 2019'}],
                       certifications=[{'name': 'Cloud Certificate', 'organization': 'Example Institute', 'period': '2020'}])
    result = preview(PROFILE, text, 'cv.txt')
    assert result['work_history'][0]['company'] == 'Example Company'
    assert result['work_history'][0]['responsibilities'] == [EVIDENCE[0]]
    assert result['education'][0]['name'] == 'BSc Computer Science'
    assert result['certifications'][0]['organization'] == 'Example Institute'
    assert 'Apache Flink' in result['skills']
    request = ResumeImport(filename='cv.txt', skills=result['skills'],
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
    request = ResumeImport(filename='cv.txt', skills=[], **{key: parsed[key] for key in ('work_history', 'education', 'certifications')})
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
    imported = merge(PROFILE, ResumeImport(filename='cv.txt', work_history=[role]), 'today')
    imported['facts'].append({'id': 'manual-duplicate', 'text': EVIDENCE[0]})
    responsibility = 'Developed and maintained production search APIs.'
    revised = {**role, 'responsibilities': [responsibility]}
    updated = merge(imported, ResumeImport(filename='cv.txt', work_history=[revised]), 'tomorrow')
    assert updated['work_history'] == [revised]
    assert [fact['text'] for fact in updated['facts'] if fact['id'].startswith('work-')] == ['Work: Staff Engineer · Example Company', responsibility]
    assert all(fact['text'] != EVIDENCE[0] for fact in updated['facts'])


def test_imported_profile_accepts_more_than_eighty_facts():
    from rolewatch.api import Profile

    skills = [f"Tool {index}" for index in range(79)]
    roles = [{"id": "example", "responsibilities": EVIDENCE}]
    request = ResumeImport(skills=skills, work_history=roles)
    saved = Profile.model_validate(merge(PROFILE, request, "today"))
    expected = [PROFILE["facts"][0]["text"]] + [f"Skill: {skill}" for skill in skills] + EVIDENCE
    assert [fact.text for fact in saved.facts] == expected


def test_model_import_grounds_each_field_and_keeps_valid_portuguese_nursing_records(monkeypatch):
    text = ('Enfermeira Registrada | Hospital Central | 2020 - 2024\n'
            'Coordenei o cuidado de pacientes em terapia intensiva.\n'
            'Educação: Enfermagem | Universidade Federal\n'
            'Certificação: Suporte Avançado de Vida | Conselho de Enfermagem\n'
            'Idiomas: Português\nHabilidades: Node.js, triagem')
    stub_resume_model(monkeypatch,
                    work_history=[{'title': 'Enfermeira Registrada', 'company': 'Hospital Central',
                    'location': 'Mars', 'period': '2020 - 2024',
                    'responsibilities': [{'source': 'Coordenei o cuidado de pacientes em terapia intensiva.'},
                                         {'source': 'Invented work.'}]}],
                    education=[{'name': 'Enfermagem', 'organization': 'Universidade Federal'}],
                    certifications=[{'name': 'Suporte Avançado de Vida', 'organization': 'Conselho de Enfermagem'}],
                    languages=['Português', 'French'], skills=['NodeJS', 'triagem'])
    result = preview(PROFILE, text, 'cv.txt')
    assert result['work_history'][0]['title'] == 'Enfermeira Registrada'
    assert result['work_history'][0]['location'] == ''
    assert result['work_history'][0]['responsibilities'] == ['Coordenei o cuidado de pacientes em terapia intensiva.']
    assert result['education'][0]['name'] == 'Enfermagem'
    assert result['certifications'][0]['name'] == 'Suporte Avançado de Vida'
    assert result['languages'] == ['Português']
    assert result['skills'] == ['triagem']


def test_profile_facts_include_saved_work_history_details():
    from rolewatch.resume import profile_facts
    profile = {**PROFILE, 'work_history': [{'id': 'old', 'title': 'Registered Nurse',
        'company': 'Central Hospital', 'location': 'Boston', 'period': '2020 - 2024',
        'responsibilities': []}]}
    facts = profile_facts(profile)
    assert any(f['text'] == 'Work: Registered Nurse · Central Hospital · Boston · 2020 - 2024'
               and f['id'].startswith('work-') for f in facts)


@pytest.mark.parametrize(("legacy_models", "budgeted"), [(False, False), (True, False), (False, True)])
def test_resume_preview_uses_repository_model(monkeypatch, legacy_models, budgeted):
    import json
    from hashlib import sha256
    from unittest.mock import Mock

    import httpx
    from langchain_openai import ChatOpenAI
    from rolewatch import config, paid_usage, resume

    def respond(request):
        payload = json.loads(request.content)
        assert payload["model"] == "gpt-6-luna"
        assert payload["reasoning_effort"] == "none"
        if budgeted:
            assert payload["max_completion_tokens"] == paid_usage.OPENAI_OUTPUT_TOKEN_LIMIT
            assert payload["service_tier"] == "default"
        system, user = payload["messages"]
        assert payload["prompt_cache_key"] == "rolewatch-" + sha256(system["content"].encode()).hexdigest()[:24]
        assert user["content"] == "Skills: SQL"
        return httpx.Response(200, json={
            "id": "chatcmpl-resume", "object": "chat.completion", "created": 0, "model": "gpt-6-luna",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": '{"skills":["SQL"]}'}}],
        })

    def connect(name, **options):
        assert name == config.OPENAI_MODEL
        # Each structured model also builds its Flex variant, which waits longer.
        assert options.pop("timeout") in (40, paid_usage.FLEX_TIMEOUT)
        assert options == {"max_retries": 0, "reasoning_effort": "none"}
        return ChatOpenAI(model=name.removeprefix("openai:"), api_key="fixture", http_client=http, **options)

    if legacy_models:
        monkeypatch.setenv("ROLEWATCH_MODEL", "openai:search-model")
        monkeypatch.setenv("ROLEWATCH_RESUME_MODEL", "openai:old-resume-model")
    else:
        monkeypatch.delenv("ROLEWATCH_MODEL", raising=False)
        monkeypatch.delenv("ROLEWATCH_RESUME_MODEL", raising=False)
    if budgeted:
        def reserve(provider, maximum):
            assert provider == "openai"
            assert 0 < maximum < 0.05  # Luna fits even when only five cents remain.
            return ("fixture", None, provider, maximum)

        record = Mock()
        monkeypatch.setattr(paid_usage, "reserve_call", reserve)
        monkeypatch.setattr(paid_usage, "record_usage", record)
    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        monkeypatch.setattr(resume, "structured_model", paid_usage.structured_model.__wrapped__)
        monkeypatch.setattr(paid_usage, "init_chat_model", connect)
        assert preview(PROFILE, "Skills: SQL", "cv.txt")["skills"] == ["SQL"]
    if budgeted:
        record.assert_called_once()
        assert record.call_args.kwargs["estimated_dollars"] is None


def test_search_target_suggestions_use_profile_and_prompt_without_saving(monkeypatch):
    profile = {
        "facts": [{"id": "skill-manual-1", "text": "Skill: Python"}],
        "work_history": [{"title": "Platform Engineer", "company": "Private Company",
                          "responsibilities": ["Built a production retrieval service."]}],
        "resume": {"filename": "private.pdf", "target_work": ["Old imported work."]},
    }
    wanted = {"titles": ["Applied AI Engineer"], "work": ["Own production retrieval systems."]}
    calls = []
    monkeypatch.setattr(api, "db", nullcontext)
    monkeypatch.setattr(paid_usage, "reserve_call", lambda *_: None)
    monkeypatch.setattr(api, "profile_data", lambda _: profile)
    monkeypatch.setattr(api, "saved_criteria", lambda _: {"titles": []})

    def structured_model(model, schema, _prompt, *, timeout, include_raw):
        assert model == config.OPENAI_MODEL
        assert schema is SearchTargetSuggestions and timeout == 40 and include_raw
        return SimpleNamespace(invoke=lambda messages: calls.append(messages) or {"parsed": wanted})

    monkeypatch.setattr("rolewatch.resume.structured_model", structured_model)
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    client = TestClient(api.app)
    direction = "Foco em posições de IA"
    response = client.post("/api/profile/work-suggestions", json={"prompt": direction})
    assert response.status_code == 200
    assert response.json() == wanted
    content = calls[0][-1][1]
    assert direction in content
    payload = json.loads(content)
    assert payload["direction"] == direction
    assert payload["skills"] == ["Python"]
    assert payload["work_history"] == [
        {"title": "Platform Engineer", "responsibilities": ["Built a production retrieval service."]},
    ]
    assert client.get("/api/criteria").json()["titles"] == []


def test_search_target_suggestions_require_provider_credentials(monkeypatch):

    monkeypatch.setenv("OPENAI_API_KEY", " ")
    monkeypatch.setattr(api, "db", nullcontext)
    monkeypatch.setattr(api, "profile_data", lambda _: {})
    assert TestClient(api.app).post("/api/profile/work-suggestions", json={}).status_code == 503

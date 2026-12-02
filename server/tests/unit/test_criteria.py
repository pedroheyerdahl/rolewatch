import pytest

from rolewatch.criteria import SearchCriteria, criteria_from

PROFILE = {"facts": [{"id": "manual", "text": "Led a data modeling project."}], "languages": ["english"]}


def test_saved_criteria_replace_the_defaults():
    assert criteria_from(PROFILE) == SearchCriteria().model_dump()
    desired = SearchCriteria(titles=[" Staff Data Engineer ", "staff data engineer", "AI Architect"],
                             skills=["MCP", "Agent evaluation"], avoid=[], salary_reference=150000, salary_preferred=185000)
    data = {**PROFILE, "criteria": desired.model_dump()}
    assert criteria_from(data)["titles"] == ["Staff Data Engineer", "AI Architect"]
    assert criteria_from(data)["avoid"] == []
    assert criteria_from(data)["salary_minimum"] == 112500
    assert "salary_reference" not in criteria_from(data) and "salary_preferred" not in criteria_from(data)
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


def test_search_brief_migrates_effective_minimum_and_rejects_invalid_target():
    old = criteria_from({'criteria': {'salary_reference': 160000, 'salary_preferred': 190000}})
    assert old['salary_minimum'] == 120000
    assert old['salary_target'] == 190000
    assert old['residence'] is None
    with pytest.raises(ValueError):
        SearchCriteria(salary_minimum=120000, salary_target=100000)

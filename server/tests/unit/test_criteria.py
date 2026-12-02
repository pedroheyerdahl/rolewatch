import pytest

from rolewatch.criteria import SearchCriteria, criteria_from, migrate_work_criteria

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


def test_search_brief_migrates_effective_minimum_and_rejects_invalid_target():
    old = criteria_from({'criteria': {'salary_reference': 160000, 'salary_preferred': 190000}})
    assert old['salary_minimum'] == 120000
    assert old['salary_target'] == 190000
    assert old['residence'] == 'BR'
    with pytest.raises(ValueError):
        SearchCriteria(salary_minimum=120000, salary_target=100000)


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

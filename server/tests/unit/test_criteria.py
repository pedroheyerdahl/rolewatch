import pytest

from rolewatch.criteria import CODE_ONLY, STAGE_FIELDS, SearchCriteria, criteria_from

PROFILE = {"facts": [{"id": "manual", "text": "Led a data modeling project."}], "languages": ["english"]}


def test_each_saved_setting_has_an_owner():
    settings = SearchCriteria.model_fields.keys() | {"residence", "authorized", "languages", "missing_skills"}
    owned = set(CODE_ONLY).union(*STAGE_FIELDS.values())
    assert not (unowned := settings - owned), f"Settings without an owner: {', '.join(sorted(unowned))}"


def test_saved_criteria_replace_the_defaults():
    assert criteria_from(PROFILE) == SearchCriteria().model_dump()
    desired = SearchCriteria(titles=[" Staff Data Engineer ", "staff data engineer", "AI Architect"],
                             skills=["MCP", "Agent evaluation"], avoid=[], target_levels=["mid", "senior", "mid"],
                             salary_minimum=112500, salary_target=185000)
    data = {**PROFILE, "criteria": desired.model_dump()}
    assert criteria_from(data)["titles"] == ["Staff Data Engineer", "AI Architect"]
    assert criteria_from(data)["target_levels"] == ["mid", "senior"]
    assert criteria_from(data)["avoid"] == []
    assert criteria_from(data)["salary_minimum"] == 112500
    assert criteria_from({"criteria": {"titles": ["AI Architect"]}})["avoid"] == SearchCriteria().avoid
    assert criteria_from({"criteria": {"titles": ["AI Architect"], "skills": []}})["skills"] == []


def test_work_authorizations_allow_every_valid_country():
    from rolewatch.countries import COUNTRIES

    countries = list(COUNTRIES["names"])
    assert len(countries) > 20
    assert SearchCriteria(authorized=[*countries, countries[0]]).authorized == countries


@pytest.mark.parametrize("field", ["titles", "skills", "avoid", "preferred_employers"])
def test_search_target_lists_allow_25_items(field):
    items = [f"Target {index}" for index in range(25)]
    assert criteria_from({"criteria": {field: items}})[field] == items


@pytest.mark.parametrize("settings", [{"salary_minimum": 120000, "salary_target": 100000},
                                      {"target_levels": ["invented"]}])
def test_search_brief_rejects_invalid_target(settings):
    with pytest.raises(ValueError):
        SearchCriteria(**settings)

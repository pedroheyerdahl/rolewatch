import pytest

from rolewatch.criteria import NON_FUNNEL_OWNERS, SETTING_FACTS, STAGE_FIELDS, SearchCriteria, criteria_from
from rolewatch.eligibility import RULES, Settings
from rolewatch.posting_facts import PostingFacts

RULE_NAMES = {rule.__name__ for rule in RULES}

PROFILE = {"facts": [{"id": "manual", "text": "Led a data modeling project."}], "languages": ["english"]}


def test_each_saved_setting_has_a_fact_and_rule_or_an_owner():
    settings = Settings.model_fields.keys() | set(STAGE_FIELDS["fit"])
    assert not (unmapped := settings - SETTING_FACTS.keys()), f"Settings without a rule: {', '.join(sorted(unmapped))}"
    for setting, (rule, fields) in SETTING_FACTS.items():
        assert rule in NON_FUNNEL_OWNERS or rule in RULE_NAMES, f"{setting} names a missing rule: {rule}"
        assert set(fields) <= PostingFacts.model_fields.keys(), f"{setting} names a missing fact"
    for step in ("fit", "ranking"):
        assert {setting for setting, (owner, _) in SETTING_FACTS.items() if owner == step} <= set(STAGE_FIELDS[step])


def test_saved_criteria_replace_the_defaults():
    assert criteria_from(PROFILE) == SearchCriteria().model_dump()
    desired = SearchCriteria(titles=[" Staff Data Engineer ", "staff data engineer", "AI Architect"],
                             skills=["MCP", "Agent evaluation"], avoid=[], target_levels=["mid", "senior", "mid"],
                             salary_minimum=112500)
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


@pytest.mark.parametrize("field", ["titles", "skills", "avoid"])
def test_search_target_lists_allow_25_items(field):
    items = [f"Target {index}" for index in range(25)]
    assert criteria_from({"criteria": {field: items}})[field] == items


@pytest.mark.parametrize("criteria", [
    {"target_levels": ["invented"]}, {"residence": "XX"}, {"residence": "br"}, {"authorized": ["US", "XX"]},
    {"employer_locations": ["ATLANTIS"]},
])
def test_search_brief_rejects_an_unknown_country_region_or_level(criteria):
    with pytest.raises(ValueError):
        SearchCriteria(**criteria)


def test_search_brief_keeps_each_location_once_and_reads_a_zero_minimum_as_unset():
    criteria = SearchCriteria(employer_locations=["EUROPE", "BR", "EUROPE"], salary_minimum=0)
    assert (criteria.employer_locations, criteria.salary_minimum) == (["EUROPE", "BR"], None)

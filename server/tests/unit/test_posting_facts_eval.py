"""Check the incident set against the facts and rules in the AI workflows spec, with no model."""
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

import pytest

from rolewatch.criteria import SearchCriteria

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = json.loads((ROOT / "server/tests/fixtures/posting_facts_eval.json").read_text(encoding="utf-8"))
SPEC = (ROOT / "docs/AI_WORKFLOWS.md").read_text(encoding="utf-8")
CASES = FIXTURE["cases"]

# Section 2.2 rows that exclude, keyed by the setting a case names as its rule.
HARD_RULES = {
    "Blocked employers": "blocked_employers",
    "Posting languages to exclude": "excluded_posting_languages",
    "Employment type": "employment_types",
    "Salary minimum, currency, and period": "salary_minimum",
    "Work arrangements": "work_arrangements",
    "Residence country": "residence",
    "Work authorization in other countries": "authorized",
    "Local payroll": "exclude_local_payroll",
    "Employer headquarters regions": "employer_locations",
    "Mandatory duties the user declines, such as on-call": "avoid_required_duties",
    "Skills the user marked as missing": "missing_skills",
    "Target responsibilities, skills, and work to avoid": "skills",
    "Languages the user speaks, from the profile": "languages",
}
RANKING_RULES = {"Target seniority": "target_levels", "Salary target": "salary_target"}
# Rows that guide search or ground claims and never decide visibility.
OTHER_ROWS = {"Target titles", "Preferred employers", "Profile facts", "Decisions and skip reasons"}
SETTINGS = {*HARD_RULES.values(), *RANKING_RULES.values()}
SOURCES = {"board_field", "application_form", "description", "research"}
CAUSES = {"no_reader", "read_failed", "deferred", "not_run"}
UNKNOWN_REASONS = {"unstated", "disagreement", *CAUSES}
STAGES = ("board", "application", "description", "research", "fit")
STAGE_SOURCES = dict(zip(STAGES, ("board_field", "application_form", "description", "research")))
REQUIREMENT_KINDS = {"work_authorization", "citizenship", "sponsorship_declined", "residency", "relocation",
                     "onsite_attendance"}
MODES = {"remote", "hybrid", "onsite"}
EMPLOYMENT_TYPES = {"full-time", "part-time", "contract", "temporary", "internship", "volunteer", "other"}
STATEMENTS = {"mandatory_duties", "required_skills", "preferred_skills", "primary_work"}


def section(heading):
    return SPEC.split(heading, 1)[1].split("\n### ", 1)[0]


def first_column(table):
    return [cells[1].strip() for line in table.splitlines()
            if line.startswith("| ") and not line.startswith("|---")
            and (cells := line.split("|"))[1].strip() not in ("Field", "Setting")]


SPEC_FIELDS = {name for cell in first_column(section("### 3.2 Posting facts")) for name in re.findall(r"`(\w+)`", cell)}


def is_country(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Z]{2}", value)


def valid_value(field, value):
    if field in ("employer", "language", "employer_hq_country"):
        return isinstance(value, str) and value
    if field == "employment_types":
        return isinstance(value, list) and value and set(value) <= EMPLOYMENT_TYPES
    if field == "local_payroll_only":
        return isinstance(value, bool)
    if field == "role_level":
        return value in ("entry", "mid", "senior", "staff_principal")
    if field in STATEMENTS:
        return isinstance(value, str) and value
    if field == "required_languages":
        return value.keys() == {"language", "level"}
    if field == "application_requirements":
        return (value.keys() == {"kind", "country"} and value["kind"] in REQUIREMENT_KINDS
                and (value["country"] is None or is_country(value["country"])))
    if field == "pay":
        return value.keys() == {"minimum", "maximum", "currency", "period", "market"} and (
            value["market"] in (None, "anywhere") or all(map(is_country, value["market"])))
    if field == "work_options":
        area, zones = value["hiring_area"], value["located_utc_range"]
        return (value.keys() == {"mode", "hiring_area", "worksites", "attendance", "located_utc_range"}
                and value["mode"] in (None, *MODES)
                and (area in (None, "anywhere") or (area and all(map(is_country, area))))
                and (zones is None or (len(zones) == 2 and zones[0] <= zones[1])))
    raise AssertionError(f"No value check for {field}")


def text_at(payload, ref):
    value = payload
    for key, index in re.findall(r"([^.\[\]]+)|\[(\d+)\]", ref):
        value = value[key] if key else value[int(index)]
    return value if isinstance(value, str) else json.dumps(value)


def source_text(posting, item):
    if item["source"] == "board_field":
        return text_at(posting["board"]["payload"], item["ref"])
    if item["source"] == "application_form":
        question = posting["application"]["questions"][int(re.fullmatch(r"questions\[(\d+)\]", item["ref"])[1])]
        return " ".join([question["text"], *question["options"]])
    if item["source"] == "description":
        return posting["description"]
    page = next(page for page in posting["research"]["pages"] if page["url"] == item["ref"])
    return page["text"]


def expectations():
    return [(case, item) for case in CASES for item in case["expected"]]


def test_spec_field_list_is_complete():
    assert SPEC_FIELDS == {
        "employer", "language", "employment_types", "pay", "work_options", "application_requirements",
        "local_payroll_only", "employer_hq_country", "required_languages", "role_level", "mandatory_duties",
        "required_skills", "preferred_skills", "primary_work",
    }


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_expected_facts_use_spec_fields_and_grounded_claims(case):
    posting = case["posting"]
    assert set(case["expected_facts"]) <= SPEC_FIELDS
    for field, fact in case["expected_facts"].items():
        assert fact["state"] in ("stated", "unstated", "unread")
        assert (fact["state"] == "unread") == ("cause" in fact)
        assert fact.get("cause", "no_reader") in CAUSES
        assert (fact["state"] == "stated") == bool(fact.get("claims"))
        for item in fact.get("claims", []):
            assert item["source"] in SOURCES
            assert valid_value(field, item["value"]), (field, item["value"])
            assert item["quote"] and item["quote"] in source_text(posting, item), (field, item["ref"])


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_sources_and_decisions_are_well_formed(case):
    posting = case["posting"]
    for source in ("application", "research"):
        state = posting[source]
        assert (state["state"] == "read") != ("cause" in state) and state.get("cause", "not_run") in CAUSES
    if posting["application"]["state"] == "read":
        assert all(question.keys() == {"text", "required", "options"} for question in posting["application"]["questions"])
    claimed = {item["source"] for fact in case["expected_facts"].values() for item in fact.get("claims", [])}
    assert "application_form" not in claimed or posting["application"]["state"] == "read"
    assert "research" not in claimed or posting["research"]["state"] == "read"
    assert case["split"] == "challenge" and case["rule"] in SETTINGS
    for item in case["expected"]:
        assert item["profile"] in FIXTURE["profiles"]
        if item["outcome"] == "excluded":
            assert item["criterion"] in HARD_RULES.values() and item["stage"] in STAGES
            # An exclusion rests on a claim from its own stage or an earlier one.
            allowed = {STAGE_SOURCES[stage] for stage in STAGES[:STAGES.index(item["stage"]) + 1] if stage != "fit"}
            assert claimed & allowed
        else:
            assert item["outcome"] == "visible"
            assert all(u["setting"] in SETTINGS and u["reason"] in UNKNOWN_REASONS for u in item.get("unknowns", []))


def test_profiles_are_valid_settings():
    for name, profile in FIXTURE["profiles"].items():
        criteria = {key: value for key, value in profile["criteria"].items() if key != "salary_target"}
        SearchCriteria(**criteria)
        assert profile.keys() == {"criteria", "blocked_employers", "languages", "missing_skills"}, name


def test_case_ids_are_unique_and_twins_share_a_group():
    assert len({case["id"] for case in CASES}) == len(CASES)
    outcomes = defaultdict(set)
    for case, item in expectations():
        outcomes[case["group"]].add(item["outcome"])
    assert all(found == {"excluded", "visible"} for group, found in outcomes.items()
               if group != "rule-ranking-only"), outcomes


def test_every_section_2_2_rule_has_an_exclusion_and_a_visible_twin():
    rows = first_column(section("### 2.2 Every saved setting is checked against a posting fact"))
    assert set(rows) == HARD_RULES.keys() | RANKING_RULES.keys() | OTHER_ROWS
    by_rule = defaultdict(set)
    for case, item in expectations():
        by_rule[case["rule"]].add(item["outcome"])
    assert {rule: outcomes for rule, outcomes in by_rule.items() if rule in HARD_RULES.values()} == {
        rule: {"excluded", "visible"} for rule in HARD_RULES.values()}
    assert by_rule["target_levels"] == {"visible"}


def test_every_unknown_reason_has_a_case():
    found = {u["reason"] for _, item in expectations() for u in item.get("unknowns", [])}
    assert found == UNKNOWN_REASONS


def test_forms_cover_every_requirement_kind_and_forms_without_one():
    forms = [case for case in CASES if case["posting"]["application"]["state"] == "read"]
    form_claims = [item for case in forms for item in case["expected_facts"].get("application_requirements", {})
                   .get("claims", []) if item["source"] == "application_form"]
    assert len(forms) >= 15
    assert {item["value"]["kind"] for item in form_claims} >= REQUIREMENT_KINDS - {"sponsorship_declined"}
    assert any("sponsor" in item["quote"] for item in form_claims)
    assert any(not case["expected_facts"].get("application_requirements", {}).get("claims") for case in forms)


def test_every_reported_posting_has_a_twin():
    reported = [case for case in CASES if case["origin"].startswith("reported")]
    groups = defaultdict(set)
    for case in CASES:
        groups[case["group"]].add(case["origin"])
    assert len(reported) == 9
    assert all("twin" in groups[case["group"]] or len(case["expected"]) > 1 for case in reported)


def test_sample_draw_is_deterministic_stratified_and_capped_per_employer():
    from rolewatch.evals.posting_facts_sample import EMPLOYER_CAP, draw

    rows = [{"workspace": workspace, "job_id": f"{kind}-{index}", "kind": kind, "company": f"{kind} employer {index % 4}"}
            for workspace in ("a", "b") for kind in ("lever", "ashby", "workday") for index in range(20)]
    first, second = draw(rows, size=18, seed=1), draw(list(reversed(rows)), size=18, seed=1)
    assert [row["job_id"] for row in first] == [row["job_id"] for row in second]
    assert Counter((row["kind"], row["workspace"]) for row in first) == {
        (kind, workspace): 3 for kind in ("lever", "ashby", "workday") for workspace in ("a", "b")}
    assert max(Counter(row["company"] for row in first).values()) <= EMPLOYER_CAP


def test_production_exclusions_name_the_setting_they_applied():
    from rolewatch.evals.posting_facts_sample import production_criterion

    assert production_criterion({"reason": "The employer lists this opening as office-based or hybrid."}) == \
        "work_arrangements"
    assert production_criterion({"reason": "Requires Kotlin.", "preference_conflict": {"kind": "missing_skill"}}) == \
        "missing_skills"
    assert production_criterion({"reason": "Other work.", "primary_work": "other"}) == "skills"
    assert production_criterion({"reason": "Something else."}) == "unattributed"


@pytest.mark.parametrize(("facts", "criteria", "expected"), [
    # A stated hiring area that omits the residence ends the posting, whatever permissions are saved.
    ({"applicant_locations": [{"value": {"country": "US"}}]}, {"residence": "BR", "authorized": ["US"]}, "residence"),
    # A region the code cannot resolve to countries states no hiring area.
    ({"applicant_locations": [{"value": {"label": "Latin America"}}]}, {"residence": "BR"}, None),
    # A Workday mode scoped to the primary worksite is not a posting-wide mode.
    ({"workplace": [{"value": "hybrid", "scope": "primary_worksite"}]}, {"work_arrangements": ["remote"]}, None),
    ({"workplace": [{"value": "hybrid"}]}, {"work_arrangements": ["remote"]}, "work_arrangements"),
])
def test_board_stage_reads_board_fields_the_way_production_does(facts, criteria, expected):
    from rolewatch.evals.posting_facts_sample import board_exclusion, board_facts

    row = {"kind": "workday", "posting": {"company": "Example", "raw": {}, "source_facts": facts},
           "criteria": criteria, "blocked": []}
    assert board_exclusion(row, board_facts(row)) == expected

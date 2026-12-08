"""Check the incident set against the facts and rules in the AI workflows spec, with no model."""
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import get_args

import pytest

from rolewatch.criteria import SearchCriteria
from rolewatch.posting_facts import UNREAD_CAUSES, ApplicationRequirement, PostingFacts
from tests.citations import quotes_cited_fields, text_at

ROOT = Path(__file__).resolve().parents[3]
FIXTURE_PATH = ROOT / "server/tests/fixtures/posting_facts_eval.json"
FIXTURE = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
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
UNKNOWN_REASONS = {"unstated", "disagreement", *UNREAD_CAUSES}
STAGES = ("board", "application", "description", "research", "fit")
STAGE_SOURCES = dict(zip(STAGES, ("board_field", "application_form", "description", "research")))
REQUIREMENT_KINDS = set(get_args(ApplicationRequirement.model_fields["kind"].annotation))


def section(heading):
    return SPEC.split(heading, 1)[1].split("\n### ", 1)[0]


def first_column(table):
    return [cells[1].strip() for line in table.splitlines()
            if line.startswith("| ") and not line.startswith("|---")
            and (cells := line.split("|"))[1].strip() not in ("Field", "Setting")]


SPEC_FIELDS = {name for cell in first_column(section("### 3.2 Posting facts")) for name in re.findall(r"`(\w+)`", cell)}


def board_text(posting, ref):
    # The employer is the name the board publishes the posting under.
    return posting["employer"] if ref == "company" else text_at(posting["board"]["payload"], ref)


def quoted_in_source(posting, item):
    if item["source"] == "board_field":
        return quotes_cited_fields(item, lambda ref: board_text(posting, ref))
    return item["quote"] in source_text(posting, item)


def source_text(posting, item):
    if item["source"] == "application_form":
        question = posting["application"]["questions"][int(re.fullmatch(r"questions\[(\d+)\]", item["ref"])[1])]
        return " ".join([question["text"], *question["options"]])
    if item["source"] == "description":
        return posting["description"]
    page = next(page for page in posting["research"]["pages"] if page["url"] == item["ref"])
    return page["text"]


def expectations():
    return [(case, item) for case in CASES for item in case["expected"]]


def test_spec_field_list_matches_posting_facts():
    assert SPEC_FIELDS == PostingFacts.model_fields.keys()


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_expected_facts_validate_as_posting_facts_with_grounded_claims(case):
    expected = case["expected_facts"]
    assert set(expected) <= SPEC_FIELDS
    assert all(set(fact) <= {"state", "claims", "unread_cause"} for fact in expected.values())
    facts = PostingFacts.model_validate(expected)
    assert {field: getattr(facts, field).state for field in expected} == {
        field: fact["state"] for field, fact in expected.items()}
    for field, fact in expected.items():
        for item in fact.get("claims", []):
            assert quoted_in_source(case["posting"], item), (field, item["ref"])


def test_board_facts_find_every_board_claim_and_no_other():
    from argparse import Namespace

    from rolewatch.evals.targets import posting_facts_board as target

    quality = target.summary([{"id": case["id"], **target.score(case, target.run(case))}
                              for case in target.cases(Namespace(dataset=FIXTURE_PATH))])
    assert (quality["primary_errors"], quality["secondary_errors"], quality["failures"]) == (0, 0, {})
    assert quality["primary_denominator"] == sum(item["source"] == "board_field" for case in CASES
                                                 for fact in case["expected_facts"].values()
                                                 for item in fact.get("claims", []))


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_sources_and_decisions_are_well_formed(case):
    posting = case["posting"]
    for source in ("application", "research"):
        state = posting[source]
        assert (state["state"] == "read") != ("cause" in state) and state.get("cause", "not_run") in UNREAD_CAUSES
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


@pytest.mark.parametrize(("posting", "criteria", "expected"), [
    # A stated hiring area that omits the residence ends the posting, whatever permissions are saved.
    ({"source_facts": {"applicant_locations": [{"value": {"country": "US"}}]}},
     {"residence": "BR", "authorized": ["US"]}, "residence"),
    # A region the code cannot resolve to countries states no hiring area.
    ({"source_facts": {"applicant_locations": [{"value": {"label": "Latin America"}}]}}, {"residence": "BR"}, None),
    # A Workday mode scoped to the primary worksite is not a posting-wide mode.
    ({"source_facts": {"workplace": [{"value": "hybrid", "scope": "primary_worksite"}]}},
     {"work_arrangements": ["remote"]}, None),
    ({"source_facts": {"workplace": [{"value": "hybrid"}]}}, {"work_arrangements": ["remote"]}, "work_arrangements"),
    ({"salary": "USD 80,000 per year", "salary_cap": {"currency": "USD", "annual_maximum": 80_000}},
     {"pay_currency": "USD", "salary_minimum": 100_000}, "salary_minimum"),
    ({"salary": "EUR 80,000 per year", "salary_cap": {"currency": "EUR", "annual_maximum": 80_000}},
     {"pay_currency": "USD", "salary_minimum": 100_000}, None),
])
def test_board_stage_reads_board_fields_the_way_production_does(posting, criteria, expected):
    from rolewatch.evals.posting_facts_sample import board_exclusion, board_facts, funnel_stage

    row = {"kind": "workday", "posting": posting, "raw": None, "criteria": criteria, "blocked": []}
    board = board_exclusion(row, board_facts(row))
    assert board == expected
    # The board rule also ends postings production kept visible.
    assert funnel_stage({"outcome": "strong"}, board) == ("board" if expected else "published")


@pytest.mark.parametrize(("citation", "expected"), [("Remote in Canada", "Canada"), ("Remote elsewhere", "")])
def test_sample_prefills_remote_country_only_with_a_saved_description_citation(citation, expected):
    from rolewatch.evals.posting_facts_sample import remote_hiring_area

    row = {
        "kind": "ashby", "raw": None, "posting": {"description": "Remote in Canada"},
        "result": {"work_location": {"arrangement": "remote", "places": ["Canada"], "evidence": {"quote": citation}}},
    }
    assert remote_hiring_area(row) == expected


def test_sample_review_sheet_keeps_posting_text_from_becoming_a_spreadsheet_formula():
    import csv

    from rolewatch.evals.posting_facts_sample import review_sheet

    case = {"id": "example", "board_kind": "ashby", "title": " =posting text", "url": "https://example.test",
            "production_result": {"outcome": "plausible"}, "form": {"state": "unread", "cause": "no_reader"},
            "prefill": {"modes_offered": ["remote"], "remote_hiring_area": "Canada", "authorization_country": ""}}
    row = next(csv.DictReader(review_sheet([case]).splitlines()))
    assert row["title"] == "' =posting text"
    assert row["remote_hiring_area"] == "Canada"


def test_board_score_counts_a_repeated_claim_each_time():
    from rolewatch.evals.targets import posting_facts_board as target

    case = {"input": {"kind": "lever"}, "expected": {"employer": ["a", "a"]}}
    assert target.score(case, {})["missed"] == {"employer": 2}
    assert target.score({**case, "expected": {}}, {"employer": {"claims": [{"source": "board_field", "value": 1}] * 2}}
                        )["wrong"] == {"employer": 2}

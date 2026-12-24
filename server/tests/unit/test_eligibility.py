import pytest

from rolewatch.countries import REGIONS
from rolewatch.eligibility import Settings, check, pay_fit, shown_pay
from rolewatch.posting_facts import Fact, PostingFacts, merge


def claim(value, source="board_field", quote=None):
    return {"value": value, "source": source, "ref": f"{source}:ref", "quote": quote or f"Quoted {value}"}


def fact(*claims, unread_cause=None):
    return {"claims": list(claims), "unread_cause": unread_cause}


def option(mode, source="board_field", quote=None, **terms):
    return claim({"mode": mode, **terms}, source, quote)


def requirement(kind, country=None, source="application_form"):
    return claim({"kind": kind, "country": country}, source)


def pay(maximum, currency="USD", period="annual", market=None):
    return claim({"maximum": maximum, "currency": currency, "period": period, "market": market},
                 "description", f"Pay: up to {maximum} {currency} {period}")


def decide(settings, **facts):
    return check(PostingFacts.model_validate(facts), Settings(**settings))


REMOTE_BR = {"residence": "BR", "work_arrangements": ["remote"]}

# Each rule: one posting it excludes and a twin it keeps.
RULE_CASES = {
    "blocked_employers": (
        {"blocked_employers": ["Acme  Corp"]},
        {"employer": fact(claim("acme corp"))},
        {"employer": fact(claim("Acme Labs"))},
    ),
    "excluded_posting_languages": (
        {"excluded_posting_languages": ["de"]},
        {"language": fact(claim("de"))},
        {"language": fact(claim("en"))},
    ),
    "employment_types": (
        {"employment_types": ["full-time"]},
        {"employment_types": fact(claim("contract"), claim("temporary", "description"))},
        {"employment_types": fact(claim("contract"), claim("full-time", "description"))},
    ),
    "target_levels": (
        {"target_levels": ["staff_principal", "senior"]},
        {"role_level": fact(claim("entry"), claim("mid", "description"))},
        {"role_level": fact(claim("mid"), claim("senior", "description"))},
    ),
    "salary_minimum": (
        # The minimum is saved yearly whatever unit the app shows it in.
        {"salary_minimum": 120000, "pay_currency": "USD", "pay_period": "monthly", "residence": "BR"},
        {"pay": fact(pay(100000))},
        {"pay": fact(pay(130000))},
    ),
    "work_arrangements": (
        {"work_arrangements": ["remote"]},
        {"work_options": fact(option("hybrid", worksites=["Berlin"]))},
        {"work_options": fact(option("hybrid", worksites=["Berlin"]), option("remote", "description"))},
    ),
    "residence": (
        REMOTE_BR,
        {"work_options": fact(option("remote", hiring_area=["US", "CA"]))},
        {"work_options": fact(option("remote", hiring_area=["US", "BR"]))},
    ),
    "authorized": (
        REMOTE_BR,
        {"work_options": fact(option("remote")),
         "application_requirements": fact(requirement("sponsorship_declined", "US"))},
        {"work_options": fact(option("remote")),
         "application_requirements": fact(requirement("relocation", "US"))},
    ),
    "exclude_local_payroll": (
        {"exclude_local_payroll": True},
        {"local_payroll_only": fact(claim(True, "description"))},
        {"local_payroll_only": fact(claim(False, "description"))},
    ),
    "employer_locations": (
        {"employer_locations": ["EUROPE"]},
        {"employer_hq_country": fact(claim("US", "research"))},
        {"employer_hq_country": fact(claim("DE", "research"))},
    ),
}


@pytest.mark.parametrize("criterion", RULE_CASES)
def test_each_rule_excludes_its_conflict_and_keeps_its_twin(criterion):
    settings, conflict, twin = RULE_CASES[criterion]
    excluded = decide(settings, **conflict)
    assert (excluded.outcome, excluded.criterion) == ("excluded", criterion)
    assert excluded.evidence
    assert decide(settings, **twin).outcome == "continue"


@pytest.mark.parametrize("levels", [[], ["staff_principal"]])
def test_a_level_above_the_targets_or_not_stated_raises_no_question(levels):
    result = decide({"target_levels": ["mid"]}, role_level=fact(*map(claim, levels)))
    assert (result.outcome, result.unknowns) == ("continue", [])


def test_the_first_rule_in_table_order_decides():
    result = decide({"blocked_employers": ["Acme"], "excluded_posting_languages": ["de"]},
                    employer=fact(claim("Acme")), language=fact(claim("de")))
    assert result.criterion == "blocked_employers"


@pytest.mark.parametrize("residence, utc_range, outcome", [
    ("BR", (-8, -5), "continue"),  # Brazil's western zones reach UTC-5.
    ("BR", (-10, -6), "excluded"),
    ("IN", (5, 6), "continue"),
    ("PT", (1, 3), "continue"),  # Mainland Portugal is UTC+1 in summer.
])
def test_a_time_zone_range_includes_a_country_when_any_of_its_zones_fits(residence, utc_range, outcome):
    result = decide({"residence": residence},
                    work_options=fact(option("remote", hiring_area="anywhere", located_utc_range=utc_range)))
    assert result.outcome == outcome
    assert result.criterion in (None, "residence")


@pytest.mark.parametrize("pay_claim", [
    pay(100000, market=["US"]),
    pay(100000, currency="EUR"),
    pay(50, period="hourly"),
    pay(None),
])
def test_pay_that_does_not_apply_to_the_candidate_stays_unverified(pay_claim):
    settings = {"salary_minimum": 120000, "pay_currency": "USD", "residence": "BR"}
    result = decide(settings, pay=fact(pay_claim, unread_cause="not_run"))
    assert result.outcome == "continue"
    [unknown] = [unknown for unknown in result.unknowns if unknown.criterion == "salary_minimum"]
    assert unknown.state == "stated"
    assert result.needs == {"salary_minimum": ["pay"]}


def test_one_pay_range_above_the_minimum_keeps_the_posting():
    settings = {"salary_minimum": 120000, "pay_currency": "USD", "residence": "BR"}
    assert decide(settings, pay=fact(pay(100000), pay(150000))).outcome == "continue"


def quoted_pay(quote, minimum=None, maximum=None, **terms):
    return claim({"minimum": minimum, "maximum": maximum, "currency": "USD", **terms}, "description", quote)


@pytest.mark.parametrize(("settings", "pay_claims", "excluded_on", "label"), [
    ({}, [pay(150000)], None, "unknown"),
    ({"pay_currency": "USD"}, [pay(150000)], None, "preferred_currency"),
    ({"pay_currency": "USD", "salary_minimum": 120000}, [pay(100000, market=["US"])], None, "unknown"),
    # The minimum is saved yearly: a monthly display does not scale it, and a monthly range counts twelve times.
    ({"pay_currency": "USD", "salary_minimum": 120000, "pay_period": "monthly"}, [pay(10000, period="monthly")],
     None, "at_or_above_minimum"),
    ({"pay_currency": "USD", "salary_minimum": 120000}, [pay(100000)], "salary_minimum", "below_minimum"),
    # A bare dollar sign may be a weaker dollar or peso: it can rule a range out, never confirm one.
    ({"pay_currency": "USD", "salary_minimum": 120000},
     [quoted_pay("$2.5K – $3K per month", 2500, 3000, period="monthly"), pay(3000, period="monthly")],
     "salary_minimum", "below_minimum"),
    ({"pay_currency": "USD", "salary_minimum": 120000}, [quoted_pay("$30,000 per month", maximum=30000, period="monthly")],
     None, "unknown"),
    ({"pay_currency": "USD"}, [quoted_pay("$30,000 per month", maximum=30000, period="monthly")], None, "unknown"),
])
def test_the_card_pay_label_uses_the_yearly_floor(settings, pay_claims, excluded_on, label):
    facts, settings = PostingFacts.model_validate({"pay": fact(*pay_claims)}), Settings(residence="BR", **settings)
    assert check(facts, settings).criterion == excluded_on
    assert pay_fit(facts, settings, excluded_on) == label


@pytest.mark.parametrize(("pay_claims", "shown"), [
    # The tiers that apply to the candidate span one range; another market's tier stays out.
    ([quoted_pay("$70K-$90K", 70000, 90000, market=["BR"]), quoted_pay("$80K-$110K", 80000, 110000),
      quoted_pay("$150K-$200K", 150000, 200000, market=["US"])], (70000, 110000, "USD", None)),
    ([quoted_pay("$150K-$200K", 150000, 200000, market=["US"])], (150000, 200000, "USD", None)),
    ([quoted_pay("$120K-$150K a year", 120000, 150000), quoted_pay("$50-$60/hr", 50, 60)],
     (120000, 150000, "USD", "annual")),
    ([quoted_pay("Up to $60/hr", maximum=60)], (None, 60, "USD", "hourly")),
    # A quote naming two periods does not say which one the amount is for.
    ([quoted_pay("$25-$30 per hour, 40 hours a week", 25, 30)], (25, 30, "USD", None)),
    # The reader could not write one end whole, so a lone "$150" would mislead.
    ([quoted_pay("$150–220K base", minimum=150)], None),
])
def test_the_list_shows_the_span_of_the_ranges_that_apply(pay_claims, shown):
    facts = PostingFacts.model_validate({"pay": fact(*pay_claims)})
    found = shown_pay(facts, Settings(residence="BR"))
    assert (found and tuple(found.values())) == shown


@pytest.mark.parametrize("unread_cause, needed", [
    (None, False), ("no_reader", False), ("read_failed", False), ("deferred", True), ("not_run", True),
])
def test_an_unknown_names_its_state_and_cause(unread_cause, needed):
    result = decide({"employment_types": ["full-time"]}, employment_types=fact(unread_cause=unread_cause))
    assert result.outcome == "continue"
    [unknown] = result.unknowns
    assert (unknown.criterion, unknown.fact) == ("employment_types", "employment_types")
    assert (unknown.state, unknown.unread_cause) == ("unread" if unread_cause else "unstated", unread_cause)
    assert result.needs == ({"employment_types": ["employment_types"]} if needed else {})


def test_an_uncertain_option_keeps_a_posting_flagged_and_still_waits_for_the_form():
    result = decide({"residence": "US", "work_arrangements": ["remote"]},
                    work_options=fact(option(None, hiring_area=["CA"], worksite_countries=["CA"]),
                                      option("remote", "description", hiring_area=["US"], uncertain=True)),
                    application_requirements=fact(unread_cause="not_run"))
    assert (result.outcome, result.work_options[0].value.hiring_area) == ("continue", ["CA"])
    assert len(result.work_options) == 1
    assert result.needs["work_arrangements"] == ["application_requirements"]


def test_sources_that_disagree_keep_the_posting_with_the_disagreement():
    result = decide({"excluded_posting_languages": ["pt"]},
                    language=fact(claim("en"), claim("pt", "description")))
    assert result.outcome == "continue"
    [unknown] = result.unknowns
    assert unknown.disagreement and len(unknown.claims) == 2


def test_empty_settings_add_no_restriction():
    unrestricted = decide({}, work_options=fact(option("onsite", hiring_area=["US"])))
    assert unrestricted.model_dump(exclude={"work_options"}) == decide({}).model_dump(exclude={"work_options"})
    assert decide({}).unknowns == []


# The shapes from the location incidents, written as facts.
REMOTE_ANYWHERE_UNPLACED = option("remote")
US_VISA_QUESTION = requirement("sponsorship_declined", "US")


def test_a_hybrid_board_label_excludes_a_remote_only_search():
    result = decide(REMOTE_BR, work_options=fact(option("hybrid", quote="Hybrid")))
    assert (result.outcome, result.criterion) == ("excluded", "work_arrangements")


@pytest.mark.parametrize("source, outcome", [("description", "continue"), ("application_form", "excluded")])
def test_office_days_of_a_hybrid_option_leave_the_remote_option_beside_it(source, outcome):
    """Only the passage that offers the hybrid option scopes its office days. A form asks every applicant."""
    offer = "Remote, or hybrid from our NYC office 3 days a week."
    result = decide(REMOTE_BR,
                    work_options=fact(option("remote", "description", offer), option("hybrid", "description", offer)),
                    application_requirements=fact(claim({"kind": "onsite_attendance", "country": None}, source,
                                                        "hybrid from our NYC office 3 days a week")))
    assert result.outcome == outcome


def test_a_residency_rule_quoted_inside_a_hybrid_option_leaves_the_remote_option_open():
    hybrid = "Hybrid applicants must live in the United States."
    result = decide(REMOTE_BR,
                    work_options=fact(option("remote", "description", "Fully remote work is available."),
                                      option("hybrid", "description", hybrid, hiring_area=["US"])),
                    application_requirements=fact(claim({"kind": "residency", "country": "US"}, "description",
                                                        "applicants must live in the United States")))
    assert result.outcome == "continue"


def test_named_worksites_and_an_attendance_question_exclude_a_remote_only_search():
    result = decide(REMOTE_BR,
                    work_options=fact(option("onsite", worksites=["Austin"]), option("onsite", worksites=["Denver"])),
                    application_requirements=fact(requirement("onsite_attendance")))
    assert (result.outcome, result.criterion) == ("excluded", "work_arrangements")
    assert [evidence.source for evidence in result.evidence] == ["board_field", "board_field", "application_form"]


@pytest.mark.parametrize("arrangements, claims, extra, outcome, unknown", [
    # A location whose mode no source states may be worked on-site or hybrid. Worksites, placed or not, and no
    # remote option exclude a remote-only search: a label that names no mode is an office. A bare country, a stated
    # mode beside it, or an attendance requirement decide as before.
    (["remote"], [option(None, worksites=["Pune, India"], hiring_area=["IN"], worksite_countries=["IN"])], {},
     "excluded", []),
    # A hiring area wider than the worksites' own countries, as `Canada | San Francisco, CA` states, stays open.
    (["remote"], [option(None, worksites=["San Francisco, CA"], hiring_area=["CA"])], {}, "continue",
     ["work_arrangements"]),
    (["remote"], [option(None, worksites=["Pune, India"], hiring_area=["IN"], worksite_countries=["IN"]),
                  option("remote", "description")], {},
     "continue", []),
    (["remote"], [option(None, worksites=["Austin, TX"])], {}, "excluded", []),
    (["remote"], [option(None, hiring_area=["BR"])], {}, "continue", ["work_arrangements"]),
    # An area beside the site may be where a remote option hires, as in `Worldwide | London`.
    (["remote"], [option(None, worksites=["London"], hiring_area="anywhere", worksite_countries=["GB"])], {}, "continue",
     ["work_arrangements"]),
    (["remote"], [option(None, worksites=["Austin, TX"]), option("onsite")], {}, "excluded", []),
    (["remote"], [option(None, worksites=["Austin, TX"])],
     {"application_requirements": fact(requirement("onsite_attendance"))}, "excluded", []),
    (["hybrid", "onsite"], [option(None, worksites=["Austin, TX"])], {}, "continue", []),
    (["hybrid"], [option(None, worksites=["Austin, TX"])], {}, "continue", ["work_arrangements"]),
    # Beside the posting's one stated office mode, the location is worked that way.
    (["hybrid"], [option(None, worksites=["Austin, TX"]), option("onsite")], {}, "excluded", []),
    (["hybrid"], [option(None, worksites=["Austin, TX"]), option("onsite"), option("remote")], {}, "continue",
     ["work_arrangements"]),
])
def test_a_location_with_no_stated_mode_and_the_selected_arrangements(arrangements, claims, extra, outcome,
                                                                                  unknown):
    result = decide({"work_arrangements": arrangements}, work_options=fact(*claims), **extra)
    assert (result.outcome, [item.criterion for item in result.unknowns]) == (outcome, unknown)


@pytest.mark.parametrize("modes", [["remote"], ["remote", "hybrid", "onsite"]])
def test_a_board_place_under_an_unread_mode_field_keeps_another_sources_exclusion_open(modes):
    """Workday's `Flexible` names no mode, so the São Paulo office may be how the job is worked from Brazil."""
    result = decide({"residence": "BR", "work_arrangements": modes}, work_options=fact(
        option(None, worksites=["São Paulo, Brazil"], hiring_area=["BR"], mode_unread=True),
        option("onsite", "description", "Onsite in the US.", hiring_area=["US"])))
    assert result.outcome == "continue"


@pytest.mark.parametrize("remote", [option("remote"), option("remote", uncertain=True)])
def test_an_open_remote_option_beside_a_worksite_no_rule_places_keeps_the_job_uncertain(remote):
    """Alone, such a worksite is a failed read that holds the job (see test_graph)."""
    result = decide({"residence": "BR", "work_arrangements": ["remote", "hybrid", "onsite"]},
                    work_options=fact(option(None, worksites=["JTC Summit"]), remote))
    assert [(item.criterion, item.unread_cause) for item in result.unknowns] == [("residence", None)]


CHILE_OFFICE = option("hybrid", quote="Santiago, Chile", hiring_area=["CL"], worksites=["Santiago, Chile"],
                      worksite_countries=["CL"])


@pytest.mark.parametrize(("claims", "outcome"), [
    # Where a location whose mode no source states can be worked from is the same whatever its mode.
    ([option(None, hiring_area=["SG"])], "excluded"),
    ([option(None, hiring_area=["BR"])], "continue"),
    ([option(None, worksites=["Austin, TX"])], "continue"),
    ([option("hybrid", "description", worksites=["Belltown"], worksite_countries=["US"])], "excluded"),
    # Beside the posting's one stated office mode, it is that option's worksite.
    ([option(None, hiring_area=["SG"]), option("onsite", "description")], "excluded"),
    # A board that lists the posting only at places in known countries places a remote option no source places,
    # whether the description or a bare Remote beside them states it. A site no country places leaves it open.
    ([option(None, hiring_area=["SG"]), option("remote", "description")], "excluded"),
    ([option(None, hiring_area=["SG"]), option("remote")], "excluded"),
    ([option(None, hiring_area=["BR"]), option("remote")], "continue"),
    ([option(None, hiring_area=["SG"]), option(None, worksites=["Austin, TX"]), option("remote")], "continue"),
    # A remote option the board lists itself stays apart from its office.
    ([CHILE_OFFICE, option("remote", quote="Remote")], "continue"),
    ([CHILE_OFFICE, option("remote", quote="[Remote - Brazil Only] Developer", uncertain=True)], "continue"),
    ([CHILE_OFFICE, option("remote", quote="Hybrid / Santiago, Chile / Fully Remote elsewhere")], "continue"),
    # One the description mentions, or the reader took from the office's own label, is worked from that country.
    ([CHILE_OFFICE, option("remote", "description", "Flexible / Hybrid / Remote")], "excluded"),
    ([CHILE_OFFICE, option("remote", quote="Santiago, Chile")], "excluded"),
    # A remote option at a worksite no country places keeps it.
    ([option(None, hiring_area=["SG"], worksites=["Singapore"]), option("remote", worksites=["Greater London"])],
     "continue"),
    # A named place in the description can be an alternative to the board. A generic office cannot.
    ([option(None, hiring_area=["DE"]), option("remote", "description", worksites=["São Paulo, Brazil"], worksite_countries=["BR"])], "continue"),
    ([option(None, hiring_area=["DE"]), option("remote", "description", worksites=["Acme office"])], "excluded"),
    # Job-specific offices alone cannot narrow a separate remote offer.
    ([option(None, worksites=["Boston, MA"], worksite_countries=["US"], mode_unread=True), option("remote")], "continue"),
    # It disputes the area another source states for the option, so neither decides alone.
    ([option(None, hiring_area=["BR", "MX"]), option("remote", "description", hiring_area=["US"])], "continue"),
    ([option(None, hiring_area=["BR"]), option("remote", hiring_area=["US"])], "continue"),
])
def test_a_location_with_no_stated_mode_states_where_the_role_hires_when_no_allowed_mode_is_described(claims, outcome):
    result = decide({"residence": "BR"}, work_options=fact(*claims))
    assert result.outcome == outcome
    assert result.criterion == ("residence" if outcome == "excluded" else None)


@pytest.mark.parametrize("area, utc_range, outcome", [(["BR"], [1, 2], "continue"), (["IN"], [-4, -2], "continue"),
                                                      (REGIONS["latam"], [1, 2], "continue"),
                                                      (["US", "BR"], [-8, -7], "excluded")])
def test_a_time_zone_range_narrows_an_area_it_overlaps_and_disputes_one_it_misses(area, utc_range, outcome):
    """`Brazil` beside "within the CET zone", or `India` beside UTC-4 to UTC-2, disagree, so the posting stays with a
    flag. Pacific hours narrow the Americas, so they still rule Brazil out."""
    claims = fact(option("remote", hiring_area=area), option("remote", "description", located_utc_range=utc_range))
    result = decide({"residence": "BR", "work_arrangements": ["remote"]}, work_options=claims)
    assert (result.outcome, [unknown.disagreement for unknown in result.unknowns]) == (
        outcome, [True] if outcome == "continue" else [])


def test_a_board_worksite_no_country_places_leaves_a_remote_option_open_whatever_its_mode():
    claims = fact(option(None, hiring_area=["SG"]), option("hybrid", worksites=["Moon Base"]), option("remote"))
    assert decide({"residence": "BR", "work_arrangements": ["remote"]}, work_options=claims).outcome == "continue"
    # Nor does a remote option that states the time zones it hires in.
    claims = fact(option(None, hiring_area=["US"]), option("remote", "description", located_utc_range=[-5, 1]))
    assert decide({"residence": "BR", "work_arrangements": ["remote"]}, work_options=claims).outcome == "continue"
    # Nor does a country listed beside it, as Workday's `Canada` beside `Greater London` is.
    claims = fact(option(None, hiring_area=["CA"], worksites=["Greater London"]), option("remote"))
    assert decide({"residence": "GB", "work_arrangements": ["remote"]}, work_options=claims).outcome == "continue"


@pytest.mark.parametrize("option_quote, rule, outcome", [
    ("Remote applicants must live in the United States.", "Remote applicants must live in the United States.",
     "continue"),
    # An option that also cites a separate residency line keeps the scope of its own statement.
    ("Remote within the United States.\n…\nRemote applicants must live in the United States.",
     "Remote within the United States. Remote applicants must live in the United States.", "continue"),
    ("Type: Remote\n…\nAll applicants must reside in the United States.",
     "All applicants must reside in the United States.", "excluded"),
])
def test_a_residency_rule_quoted_with_one_option_does_not_restrict_the_others(option_quote, rule, outcome):
    result = decide({"residence": "BR", "work_arrangements": ["remote", "hybrid"]},
                    work_options=fact(option("remote", "description", option_quote, hiring_area=["US"]),
                                      option("hybrid", "description")),
                    application_requirements=fact(claim({"kind": "residency", "country": "US"}, "description", rule)))
    assert result.outcome == outcome


@pytest.mark.parametrize(("authorized", "outcome", "unknown"), [(["BR"], "excluded", []), ([], "continue", ["authorized"]),
                                                             (["US"], "continue", [])])
def test_a_required_citizenship_excludes_only_when_saved_authorizations_leave_it_out(authorized, outcome, unknown):
    result = decide({"residence": "BR", "authorized": authorized},
                    work_options=fact(option("remote", "description", hiring_area="anywhere")),
                    application_requirements=fact(claim({"kind": "citizenship", "country": "US"}, "description")))
    assert (result.outcome, [item.criterion for item in result.unknowns]) == (outcome, unknown)


def test_an_attendance_requirement_removes_a_stated_remote_option():
    result = decide(REMOTE_BR, work_options=fact(option("remote", "description")),
                    application_requirements=fact(requirement("onsite_attendance")))
    assert (result.outcome, result.criterion) == ("excluded", "work_arrangements")


@pytest.mark.parametrize("asked, authorized, outcome", [
    (["US"], [], "excluded"), (["US"], ["US"], "continue"),
    # "Are you eligible to work in the United States or Canada?" takes either.
    (["US", "CA"], [], "excluded"), (["US", "CA"], ["CA"], "continue"),
])
def test_an_authorization_question_hires_in_the_countries_it_names(asked, authorized, outcome):
    result = decide({"residence": "BR", "authorized": authorized},
                    application_requirements=fact(*(requirement("work_authorization", code) for code in asked)))
    assert (result.outcome, result.criterion, result.unknowns) == (
        outcome, "authorized" if outcome == "excluded" else None, [])


def test_a_remote_option_with_no_hiring_area_and_no_form_reader_stays_visible_with_the_reason():
    result = decide(REMOTE_BR, work_options=fact(REMOTE_ANYWHERE_UNPLACED),
                    application_requirements=fact(unread_cause="no_reader"))
    assert result.outcome == "continue"
    assert [(unknown.criterion, unknown.fact, unknown.state, unknown.unread_cause) for unknown in result.unknowns] == [
        ("residence", "work_options", "unstated", None),
        ("authorized", "application_requirements", "unread", "no_reader"),
    ]
    assert result.needs == {}


def test_a_visa_question_places_a_remote_option_with_no_hiring_area():
    result = decide(REMOTE_BR, work_options=fact(REMOTE_ANYWHERE_UNPLACED),
                    application_requirements=fact(US_VISA_QUESTION))
    assert (result.outcome, result.criterion) == ("excluded", "authorized")
    assert [evidence.value.kind for evidence in result.evidence] == ["sponsorship_declined"]


def test_a_stated_hiring_area_outranks_a_visa_question():
    result = decide(REMOTE_BR,
                    work_options=fact(REMOTE_ANYWHERE_UNPLACED, option("remote", "description", hiring_area=["BR"])),
                    application_requirements=fact(US_VISA_QUESTION))
    assert (result.outcome, result.unknowns) == ("continue", [])


def test_explicit_remote_hiring_region_includes_the_listed_worksite():
    site = option("remote", worksites=["Buenos Aires"], worksite_countries=["AR"], hiring_area=["AR"])
    region = option("remote", "description", hiring_area=REGIONS["latam"], area_basis="hiring")
    result = decide(REMOTE_BR, work_options=fact(site, region))
    assert (result.outcome, result.unknowns) == ("continue", [])


def test_a_description_and_a_board_field_that_place_the_remote_option_differently_disagree():
    result = decide(REMOTE_BR, work_options=fact(option("remote", hiring_area=["US"]),
                                                 option("remote", "description", hiring_area=["BR"])))
    assert result.outcome == "continue"
    [unknown] = result.unknowns
    assert (unknown.criterion, unknown.disagreement) == ("residence", True)
    assert [evidence.value.hiring_area for evidence in unknown.claims] == [["US"], ["BR"]]


def test_a_residency_requirement_places_every_option():
    result = decide({"residence": "BR"}, application_requirements=fact(requirement("residency", "US")))
    assert (result.outcome, result.criterion) == ("excluded", "residence")


@pytest.mark.parametrize("area, asked, outcome", [
    # A form that accepts some of the countries an ad opens to hires in those.
    (REGIONS["latin america"], ["AR", "UY"], "excluded"), ("anywhere", ["AR", "UY"], "excluded"),
    # Living in any country the question names is enough.
    (REGIONS["latin america"], ["AR", "BR"], "continue"),
    # One form serves openings for different countries, so its list does not open this one to the residence.
    (["DE"], ["AR", "BR"], "excluded"),
    # A form that misses the ad's whole area contradicts it, and code cannot tell which is right.
    (REGIONS["latin america"], ["US"], "continue"),
])
def test_a_forms_countries_narrow_an_area_they_overlap(area, asked, outcome):
    quote = "Which country do you live in?"
    result = decide(REMOTE_BR, work_options=fact(option("remote", "description", hiring_area=area)),
                    application_requirements=fact(*(
                        claim({"kind": "residency", "country": code}, "application_form", quote) for code in asked)))
    assert result.outcome == outcome


def test_a_relocation_requirement_never_excludes():
    result = decide(REMOTE_BR, work_options=fact(option("remote", hiring_area=["BR"])),
                    application_requirements=fact(requirement("relocation", "US")))
    assert result == decide(REMOTE_BR, work_options=fact(option("remote", hiring_area=["BR"])))


def test_the_same_input_gives_the_same_decision():
    facts = {"work_options": fact(option("remote", hiring_area=["US"]), option("remote", "description")),
             "application_requirements": fact(US_VISA_QUESTION, unread_cause="deferred"),
             "pay": fact(pay(90000, market=["US"]))}
    settings = {**REMOTE_BR, "salary_minimum": 100000, "pay_currency": "USD"}
    assert decide(settings, **facts) == decide(settings, **facts) == decide(settings, **facts)


def test_merge_keeps_every_claim_and_resolves_each_state():
    board = PostingFacts.model_validate({"work_options": fact(option("remote")), "pay": fact()})
    form = PostingFacts.model_validate({"application_requirements": fact(unread_cause="no_reader")})
    description = PostingFacts.model_validate({
        "work_options": fact(option("remote", "description", hiring_area=["BR"])),
        "pay": fact(unread_cause="not_run"),
    })
    merged = merge(board, form, description)
    assert [claim.source for claim in merged.work_options.claims] == ["board_field", "description"]
    assert (merged.work_options.state, merged.pay.state, merged.application_requirements.state,
            merged.employer.state) == ("stated", "unread", "unread", "unstated")
    assert merged.pay.unread_cause == "not_run"
    assert Fact().state == "unstated"


def test_merge_keeps_a_pending_cause_whatever_the_order():
    form = PostingFacts.model_validate({"application_requirements": fact(unread_cause="no_reader")})
    description = PostingFacts.model_validate({"application_requirements": fact(unread_cause="not_run")})
    for records in ((form, description), (description, form)):
        assert merge(*records).application_requirements.unread_cause == "not_run"


@pytest.mark.parametrize("value", ["pt-BR", "PT", "Portuguese"])
def test_a_posting_language_uses_the_setting_code(value):
    with pytest.raises(ValueError):
        PostingFacts.model_validate({"language": fact(claim(value))})

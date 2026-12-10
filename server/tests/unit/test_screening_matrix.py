"""Board location shapes x description shapes x searches, through the screening graph's check.

The expected outcome comes from the product rule, written here on its own: a posting is excluded only when it states
at least one way to work and none of them fits the search. A board place in a known country is that option's hiring
area. A pay tier label states no option. A mode stated in a sentence that also names an amount is uncertain: it keeps the
posting when it could fit the search and is otherwise left out. An option that names no place is the same option as
one of its mode that names one.
"""
import itertools
import time

import pytest
from pydantic import create_model

from rolewatch import description_facts, graph
from rolewatch.boards.facts import board_facts
from rolewatch.countries import COUNTRIES
from rolewatch.eligibility import Settings
from rolewatch.posting_facts import Fact, PostingFacts

Reading = create_model("Reading", **{name: (group.output, ...) for name, group in description_facts.GROUPS.items()})
ANY = ["remote", "hybrid", "onsite"]

# Each board label, with the options the board reads from it: mode (None when unstated) and hiring area.
BOARDS = {
    "none": (None, []),
    "remote-us": ("Remote - United States", [("remote", "US")]),
    "remote-br": ("Remote - Brazil", [("remote", "BR")]),
    "onsite-toronto": ("Toronto, Ontario, Canada", [(None, "CA")]),
    "hybrid-boston": ("Hybrid - Boston, United States", [("hybrid", "US")]),
}


def remote(quote, area=None):
    return {"mode": "remote", "hiring_area": [area] if area else None, "quote": quote}


def hybrid(quote, area=None):
    return {"mode": "hybrid", "hiring_area": [area] if area else None, "quote": quote}


def onsite(quote):
    return {"mode": "onsite", "hiring_area": None, "quote": quote}


# Each description, the readings the model returns for it, and the options the rule says it states: mode, area (None
# when unstated), and whether the option is uncertain.
DESCRIPTIONS = {
    "silent": ("Build data pipelines.", [], []),
    "clean-remote-br": ("This role is fully remote within Brazil.",
                        [remote("This role is fully remote within Brazil.", "Brazil")], [("remote", "BR", False)]),
    "pay-label": ("U.S. Remote: $100,000 - $120,000", [remote("U.S. Remote", "U.S.")], []),
    "pay-label-paren": ("Remote (U.S. only): $100,000–$120,000", [remote("Remote (U.S.", "U.S.")], []),
    "inline-remote-br": ("Fully remote within Brazil (salary $100,000–$120,000).",
                         [remote("Fully remote within Brazil", "Brazil")], [("remote", "BR", True)]),
    "inline-remote-us": ("Location: Remote (US) | Salary: $150,000", [remote("Remote (US)", "US")],
                         [("remote", "US", True)]),
    "inline-hybrid": ("Hybrid in Boston, 3 days a week, salary $150,000.",
                      [hybrid("Hybrid in Boston, 3 days a week")], [("hybrid", None, True)]),
    "mixed-options": ("Remote within the United States.\nHybrid in Boston, 3 days a week, salary $150,000.",
                      [remote("Remote within the United States.", "United States"),
                       hybrid("Hybrid in Boston, 3 days a week, salary $150,000.")],
                      [("remote", "US", False), ("hybrid", None, True)]),
    "tiers-dash": ("Remote: $100,000\nHybrid Boston - $150,000",
                   [remote("Remote:"), hybrid("Hybrid Boston - $150,000")], [("hybrid", None, True)]),
    "label-then-onsite": ("Remote (U.S. only): $100,000–$120,000\nThis is an on-site role in Austin, Texas.",
                          [remote("Remote (U.S. only)", "U.S."), onsite("This is an on-site role in Austin, Texas.")],
                          [("onsite", None, False)]),
    "lowercase-inline": ("fully remote in brazil. salary: $100,000", [remote("fully remote in brazil.", "brazil")],
                         [("remote", "BR", True)]),
    "sentence-then-salary": ("Fully remote in Brazil. Salary: $100,000 per year.",
                             [remote("Fully remote in Brazil. Salary: $100,000 per year.", "Brazil")],
                             [("remote", "BR", False)]),
    "sentence-then-amount": ("Fully remote in Peru. $100,000 per year.",
                             [remote("Fully remote in Peru.", "Peru")], [("remote", "PE", False)]),
}

SEARCHES = {
    "br-remote": ("BR", ["remote"]),
    "us-remote": ("US", ["remote"]),
    "br-office": ("BR", ["hybrid", "onsite"]),
    "us-office": ("US", ["hybrid", "onsite"]),
    "br-any": ("BR", []),
    "us-any": ("US", []),
}


def expected(board, description, search, uncertain=True):
    residence, modes = SEARCHES[search]
    allowed = modes or ANY

    def fits(mode, area):
        # A board place with no stated mode may be worked on-site or hybrid, never remote.
        return (mode in allowed if mode else bool({"hybrid", "onsite"} & set(allowed))) and area in (None, residence)

    # A board that lists the posting only at places in known countries hires there, also for a sure option no source
    # places.
    places = [area for mode, area in BOARDS[board][1] if not mode]
    options = [(mode, area, False) for mode, area in BOARDS[board][1]] + [
        (mode, lent, uncertain) for mode, area, uncertain in DESCRIPTIONS[description][2]
        for lent in (places if area is None and not uncertain and places else [area])]
    # An uncertain option that could not fit the search is left out.
    options = [(mode, area) for mode, area, unsure in options if not unsure or uncertain and fits(mode, area)]
    if not options:
        return "continue"
    # An option that names no place is the same option as one of its mode that does, which states where it hires.
    placed = {mode for mode, area in options if area}
    return "continue" if any(fits(mode, area) for mode, area in options if area or mode not in placed) else "excluded"


def run(board, raw, text, readings, residence, modes, requirements=(), failed=(), pending=(), deferred=()):
    """`failed` names description fields whose read failed, `deferred` those a spending limit left unread, and `pending`
    the stages not run yet."""
    board_read = board_facts(board, raw, {})
    reading = Reading.model_validate({
        "work_options": [{"hiring_area": None, "worksites": [], "attendance": None, "zone_words": None} | item
                         for item in readings],
        "application_requirements": list(requirements), "employment": {"employment_types": [], "local_payroll_only": None},
        "pay": [], "employer_hq_country": None, "required_languages": [], "role_level": None,
        "duties_and_skills": {"statements": []}, "primary_work": []})
    description_read, dropped = description_facts.ground(reading, text)
    description_read = description_read.model_copy(update={field: Fact(unread_cause="read_failed") for field in failed}
                                                   | {field: Fact(unread_cause="deferred") for field in deferred})
    stages = {"board_facts": board_read, "application_facts": PostingFacts(), "description_facts": description_read,
              "research_facts": PostingFacts()}
    state = {"stages": {name: read for name, read in stages.items() if name not in pending}}
    settings = Settings(residence=residence, work_arrangements=modes)
    result = graph.check(graph.facts_of(state), settings, graph.unconfirmed_rules(state))
    envelope = {"posting": {"url": "https://jobs.example/1", "description": text},
                "profile": {"criteria": settings.model_dump(exclude={"blocked_employers"})}}
    published = graph.card({**state, "input": envelope, "check": result},
                           None if result.outcome == "excluded" else graph.result("good", "Fits."))
    return result, published, board_read, description_read, dropped, graph.next_stage(state, result)


def screen(board, description, search):
    label, _ = BOARDS[board]
    text, readings, _ = DESCRIPTIONS[description]
    result, published, board_read, description_read, dropped, _ = run(
        "greenhouse", {"location": {"name": label}} if label else {}, text, readings, *SEARCHES[search])
    assert not dropped
    return result, published, board_read, description_read


@pytest.mark.parametrize("board, description, search", list(itertools.product(BOARDS, DESCRIPTIONS, SEARCHES)))
def test_a_posting_is_excluded_only_when_no_stated_option_fits_the_search(board, description, search):
    result, published, board_read, description_read = screen(board, description, search)
    # The readers state the options the rule above is written against.
    assert [(claim.value.mode, (claim.value.hiring_area or [None])[0]) for claim in board_read.work_options.claims] \
        == BOARDS[board][1]
    assert [(claim.value.mode, (claim.value.hiring_area or [None])[0], claim.value.uncertain)
            for claim in description_read.work_options.claims] == DESCRIPTIONS[description][2]
    assert result.outcome == expected(board, description, search), result
    # The inbox shows only certain options, and a posting only an uncertain option keeps is flagged.
    certain = [(mode, area) for mode, area in BOARDS[board][1]] \
        + [(mode, area) for mode, area, unsure in DESCRIPTIONS[description][2] if not unsure]
    if place := published.get("work_location"):
        assert any(place["arrangement"] == mode and (area is None or place["places"] == [COUNTRIES["names"][area]])
                   for mode, area in certain), place
    else:
        assert not certain
    if expected(board, description, search, uncertain=False) == "excluded" and result.outcome == "continue":
        assert published["location_scope"] == "unknown", published


# A description that states no way to work.
BUILD = "Build things."


def label(name):
    return {"location": {"name": name}}


def lever(name, country):
    return {"categories": {"location": name}, "country": country}


def workday(name):
    return {"jobPostingInfo": {"location": name}}


# Postings the readers once misread, one per rule, with the outcome the rule gives: board, raw, text, readings,
# residence, modes, outcome.
POSTINGS = {
    # A mode beside a pay field on one line, even after an initial, is uncertain: it keeps a search it fits.
    "initial-then-salary": ("greenhouse", label("New York, NY, United States"),
                            "Remote within the U.S. Salary: $150,000 per year.",
                            [remote("Remote within the U.S.", "U.S.")], "US", ["remote"], "continue"),
    "mode-after-amount": ("greenhouse", label("Pune, India"), "$100,000; this role is remote.",
                          [remote("this role is remote.")], "US", ["remote"], "continue"),
    "comma-salary": ("greenhouse", label("Remote - United States"), "Remote Brazil, Salary: $100,000",
                     [remote("Remote Brazil", "Brazil")], "BR", ["remote"], "continue"),
    "no-residence": ("greenhouse", label("Pune, India"), "Fully remote within India (salary INR 3,000,000).",
                     [remote("Fully remote within India", "India")], None, ["remote"], "continue"),
    "wrapped-line": ("greenhouse", label("Remote"), "Fully remote within Brazil (salary\n$100,000 per year).",
                     [remote("Fully remote within Brazil", "Brazil")], "CA", ["remote"], "continue"),
    # A mode whose quote is not in the text is uncertain too.
    "quote-not-in-text": ("greenhouse", label("Pune, India"), BUILD, [remote("Remote across India")], "IN",
                          ["remote"], "continue"),
    # A label tier above a line of pay is pay; a time or a 401k is no amount.
    "tier-above-labelled-amount": ("greenhouse", label("Remote"),
                                   "Remote (Canada):\nBase salary range: CAD 160,000 - 190,000",
                                   [remote("Remote (Canada):", "Canada")], "US", ["remote"], "continue"),
    "tier-above-trailing-code": ("greenhouse", label("Remote"), "Remote, United States:\n150,000 - 180,000 USD",
                                 [remote("Remote, United States", "United States")], "CA", ["remote"], "continue"),
    "tier-trailing-code": ("greenhouse", label("Berlin, Germany"), "Remote Germany: 60.000 - 70.000 EUR",
                           [remote("Remote Germany", "Germany")], "DE", ["remote"], "excluded"),
    "401k-is-no-amount": ("greenhouse", {}, "This is a remote role in the US with 401k PTO and equity.",
                          [remote("This is a remote role in the US with 401k PTO and equity.", "US")], "BR",
                          ["remote"], "excluded"),
    # A quote that also appears as a pay tier is read where it states the mode.
    "quote-also-a-tier": ("greenhouse", label("New York, NY, United States"),
                          "Remote (US): $150,000 - $180,000\n\nThis role is Remote (US) or hybrid in New York.",
                          [remote("Remote (US)", "US")], "US", ["remote"], "continue"),
    # A heading of pay alone makes a mode under it uncertain, only within its section; a mixed heading does not.
    "pay-line-above": ("greenhouse", label("Toronto, Ontario, Canada"),
                       "About the role\nBase salary: $150,000 - $180,000\n"
                       "This is a remote position open to candidates in Canada.",
                       [remote("This is a remote position open to candidates in Canada.", "Canada")], "CA", ["remote"],
                       "continue"),
    "compensation-and-benefits": ("greenhouse", {},
                                  "Build things.\nCompensation & Benefits\n- Competitive salary\n"
                                  "- We operate on a hybrid work model", [hybrid("We operate on a hybrid work model")],
                                  "DE", ["remote"], "excluded"),
    "lone-equity-line": ("greenhouse", {}, "What we offer\nHealth insurance\nEquity\nWe operate on a hybrid work model",
                         [hybrid("We operate on a hybrid work model")], "DE", ["remote"], "excluded"),
    "next-section": ("greenhouse", label("Remote"),
                     "Compensation\nThe range is $150,000 - $180,000.\n\nThis role is fully remote within Canada.",
                     [remote("This role is fully remote within Canada.", "Canada")], "US", ["remote"], "excluded"),
    # The mode words are one table for labels and descriptions; a quote copied without its hyphen still grounds.
    "home-based-label": ("workday", workday("Home-based, United Kingdom"), BUILD, [], "GB", ["remote"], "continue"),
    "home-based-elsewhere": ("workday", workday("Home-based, United Kingdom"), BUILD, [], "BR", ["remote"],
                             "excluded"),
    "homeoffice": ("greenhouse", label("Berlin, Germany"),
                   "Die Stelle ist zu 100% im Homeoffice innerhalb Deutschlands möglich.",
                   [remote("Die Stelle ist zu 100% im Homeoffice innerhalb Deutschlands möglich.")], "DE", ["remote"],
                   "continue"),
    "hyphen-dropped": ("greenhouse", label("Berlin, Germany"), "This role is fully-remote within Germany.",
                       [remote("This role is fully remote within Germany.", "Germany")], "DE", ["remote"], "continue"),
    "virtual-interviews": ("greenhouse", label("Remote"), "All interviews are virtual for candidates across the US.",
                           [remote("All interviews are virtual for candidates across the US.", "US")], "BR",
                           ["remote"], "continue"),
    # A place is in a known country only when it reads cleanly.
    "mode-inside-place": ("greenhouse", label("100% Remote, Brazil"), BUILD, [], "BR", ["remote"], "continue"),
    "unread-mode-field": ("workday", {"jobPostingInfo": {"location": "Toronto, Ontario, Canada",
                                                         "remoteType": "Flexible"}}, BUILD, [], "CA", ["remote"],
                          "continue"),
    "georgia-state": ("greenhouse", label("Atlanta, Georgia"), BUILD, [], "US", [], "continue"),
    "georgia-in-a-list": ("greenhouse", label("Georgia, Armenia"), BUILD, [], "GE", ["onsite"], "continue"),
    "georgia-in-description": ("greenhouse", {}, "This is a fully remote position open to residents of Georgia.",
                               [remote("This is a fully remote position open to residents of Georgia.", "Georgia")],
                               "US", ["remote"], "continue"),
    "lebanon-nh": ("greenhouse", label("Lebanon, NH"), BUILD, [], "US", ["onsite"], "continue"),
    "two-countries": ("greenhouse", label("Remote - Canada, United States"), BUILD, [], "CA", ["remote"], "continue"),
    "city-and-country-named-alike": ("greenhouse", label("Luxembourg, Luxembourg"), BUILD, [], "LU", ["remote"],
                                     "excluded"),
    # An office option is worked in its worksites' countries. A bare city reads only as the board places it, since the
    # most populous Santa Clara is in Cuba.
    "office-in-a-known-country": ("greenhouse", {}, "Hybrid working, 6 days per month in Wrocław, Poland.",
                                  [hybrid("Hybrid working, 6 days per month in Wrocław, Poland.")
                                   | {"worksites": ["Wrocław, Poland"]}], "BR", ["remote", "hybrid"], "excluded"),
    "office-city-the-board-places": ("greenhouse", label("Berlin, Germany"), "Hybrid in our Berlin office.",
                                     [hybrid("Hybrid in our Berlin office.") | {"worksites": ["Berlin"]}], "FR", [],
                                     "excluded"),
    "office-bare-city": ("greenhouse", {}, "Hybrid in our Santa Clara office.",
                         [hybrid("Hybrid in our Santa Clara office.") | {"worksites": ["Santa Clara"]}], "US",
                         ["hybrid"], "continue"),
    # A board's one country field holds only for places that name no other country.
    "lever-several-places": ("lever", lever("San Francisco, CA; Toronto, ON, Canada", "US"), BUILD, [], "CA",
                             ["onsite", "hybrid"], "continue"),
    "lever-other-country": ("lever", lever("São Paulo, Brazil", "US"), BUILD, [], "BR", ["onsite"], "continue"),
    "lever-one-place": ("lever", lever("Atlanta, Georgia", "US"), BUILD, [], "BR", ["remote"], "excluded"),
    # A label's own mode beside a posting-wide one is another option.
    "secondary-remote-place": ("ashby", {"location": "New York, NY, United States", "workplaceType": "Hybrid",
                                         "secondaryLocations": [{"location": "Remote - Canada"}]}, BUILD, [], "CA",
                               ["remote"], "continue"),
    "secondary-bare-remote": ("ashby", {"location": "New York, NY, United States", "workplaceType": "Hybrid",
                                        "secondaryLocations": [{"location": "Remote"}]}, BUILD, [], "US", ["remote"],
                              "continue"),
}


@pytest.mark.parametrize("name", POSTINGS)
def test_postings_once_misread(name):
    *posting, outcome = POSTINGS[name]
    result, published, board_read, description_read, *_ = run(*posting)
    assert result.outcome == outcome, (result, board_read.work_options, description_read.work_options)


# Postings whose card or next read once ignored an option screening removed: board, raw, text, readings, residence,
# modes, then the outcome, the card's location and the stage screening reads next.
REMOVED_OPTIONS = {
    # Required office days remove the board's remote option, so the card shows the hybrid role.
    "attendance-removes-remote": (
        ("greenhouse", label("Remote, Brazil"),
         "This is a hybrid role in São Paulo, Brazil. You must work from the office three days a week.",
         [hybrid("This is a hybrid role in São Paulo, Brazil.", "Brazil")], "BR", [],
         [{"kind": "onsite_attendance", "country": None,
           "quote": "You must work from the office three days a week."}]),
        ("continue", ("hybrid", ["Brazil"]), "fit")),
    # An uncertain option that fits keeps the posting, and a failed details read still leaves the form to read.
    "uncertain-option-with-failed-details": (
        ("greenhouse", label("Toronto, Ontario, Canada"), "Fully remote within Brazil (salary $100,000–$120,000).",
         [remote("Fully remote within Brazil", "Brazil")], "BR", [], (), ("application_requirements",),
         ("application_facts", "research_facts")),
        ("continue", (None, ["Canada"]), "application_facts")),
    # A stated requirement still applies when the mode in the same sentence is uncertain.
    "required-office-days-beside-uncertain-mode": (
        ("greenhouse", label("Remote - Brazil"),
         "This is a hybrid role in Brazil, all employees must work from our office three days a week, "
         "and salary is $150,000.",
         [hybrid("This is a hybrid role in Brazil, all employees must work from our office three days a week",
                 "Brazil")], "BR", ["remote"],
         [{"kind": "onsite_attendance", "country": None,
           "quote": "all employees must work from our office three days a week"}]),
        ("excluded", None, "publish")),
    "attendance-removes-only-option": (
        ("greenhouse", label("Remote"), "You must work from our office three days a week.", [], "BR",
         ["remote", "hybrid"], [{"kind": "onsite_attendance", "country": None,
                                "quote": "You must work from our office three days a week."}]),
        ("continue", None, "fit")),
    # The card shows the option open to the residence, not another the residence rules out.
    "option-open-to-the-residence": (
        ("greenhouse", label("Remote - United States"), "This is a hybrid role in São Paulo, Brazil.",
         [hybrid("This is a hybrid role in São Paulo, Brazil.", "Brazil")], "BR", []),
        ("continue", ("hybrid", ["Brazil"]), "fit")),
}


@pytest.mark.parametrize("name", REMOVED_OPTIONS)
def test_the_card_and_the_next_read_follow_the_options_screening_keeps(name):
    posting, (outcome, place, stage) = REMOVED_OPTIONS[name]
    result, published, *_, route = run(*posting)
    assert result.outcome == outcome, result
    shown = published["work_location"]
    assert ((shown["arrangement"], shown["places"]) if shown else None) == place, shown
    assert route == stage


def test_a_description_a_spending_limit_left_unread_overturns_no_exclusion():
    result, *_, route = run("greenhouse", label("Remote (Ukraine)"), BUILD, [], "BR", ["remote"],
                            deferred=("work_options",))
    assert (result.outcome, route) == ("excluded", "publish"), result
    # A read that failed is no evidence against the job, so the exclusion waits as an unknown.
    result, *_ = run("greenhouse", label("Remote (Ukraine)"), BUILD, [], "BR", ["remote"], failed=("work_options",))
    assert result.outcome == "continue", result


def test_splitting_statements_takes_linear_time():
    started = time.perf_counter()
    list(description_facts.statements("A. " * 20_000))
    assert time.perf_counter() - started < 0.5


def test_a_quote_repeated_on_a_long_line_is_read_quickly():
    reading = description_facts.WorkOptionReading(mode="remote", hiring_area=None, worksites=[], attendance=None,
                                                  zone_words=None, quote="Remote")
    started = time.perf_counter()
    description_facts.work_option(reading, "Remote", "Remote work is great. " * 2300)
    assert time.perf_counter() - started < 1

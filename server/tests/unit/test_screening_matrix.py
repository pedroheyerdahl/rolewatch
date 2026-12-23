"""Board location shapes x description shapes x searches, through the screening graph's check.

The expected outcome comes from the product rule, written here on its own: a posting is excluded only when it states
at least one way to work and none of them fits the search. A board place in a known country is that option's hiring
area. An option that names no place is the same option as
one of its mode that names one.
"""
import itertools
import time

import pytest
from pydantic import create_model

from rolewatch import description_facts, graph, index_match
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


# Posting text, reader output and expected (mode, hiring country).
DESCRIPTIONS = {
    "silent": ("Build data pipelines.", [], []),
    "clean-remote-br": ("This role is fully remote within Brazil.",
                        [remote("This role is fully remote within Brazil.", "BR")], [("remote", "BR")]),
    "mixed-options": ("Remote within the United States.\nHybrid in Boston, 3 days a week.",
                      [remote("Remote within the United States.", "US"),
                       hybrid("Hybrid in Boston, 3 days a week.")],
                      [("remote", "US"), ("hybrid", None)]),
    "label-then-onsite": ("Remote (U.S. only): $100,000–$120,000\nThis is an on-site role in Austin, Texas.",
                          [onsite("This is an on-site role in Austin, Texas.")], [("onsite", None)]),
    "sentence-then-salary": ("Fully remote in Brazil. Salary: $100,000 per year.",
                             [remote("Fully remote in Brazil. Salary: $100,000 per year.", "BR")],
                             [("remote", "BR")]),
    "sentence-then-amount": ("Fully remote in Peru. $100,000 per year.",
                             [remote("Fully remote in Peru.", "PE")], [("remote", "PE")]),
}

SEARCHES = {
    "br-remote": ("BR", ["remote"]),
    "us-remote": ("US", ["remote"]),
    "br-office": ("BR", ["hybrid", "onsite"]),
    "us-office": ("US", ["hybrid", "onsite"]),
    "br-any": ("BR", []),
    "us-any": ("US", []),
}


def expected(board, description, search):
    residence, modes = SEARCHES[search]
    allowed = modes or ANY

    def fits(mode, area):
        # A board place with no stated mode may be worked on-site or hybrid, never remote.
        return (mode in allowed if mode else bool({"hybrid", "onsite"} & set(allowed))) and area in (None, residence)

    # A board that lists the posting only at places in known countries hires there, also for a sure option of the
    # description that no source places, whatever mode the board gives those places.
    places = [area for mode, area in BOARDS[board][1] if mode != "remote"]
    options = BOARDS[board][1] + [(mode, lent) for mode, area in DESCRIPTIONS[description][2]
                                 for lent in (places if area is None and places else [area])]
    if not options:
        return "continue"
    # An option that names no place is the same option as one of its mode that does, which states where it hires.
    placed = {mode for mode, area in options if area}
    return "continue" if any(fits(mode, area) for mode, area in options if area or mode not in placed) else "excluded"


def run(board, raw, text, readings, residence, modes, requirements=(), failed=(), pending=()):
    """`failed` names description fields whose read failed, and `pending` the stages not run yet."""
    board_read = board_facts(board, raw, {})
    reading = Reading.model_validate({
        "work_options": [{"area_basis": "hiring" if item.get("hiring_area") else None, "area_quote": None,
                          "countries": [], "hiring_area": None, "worksites": [], "attendance": None,
                          "zone_quote": None, "zone_words": None} | item for item in readings],
        "application_requirements": list(requirements), "employment": {"employment_types": [], "local_payroll_only": None},
        "pay": [], "employer_hq_country": None, "role_level": None})
    description_read, dropped = description_facts.ground(reading, text, [c.quote for c in board_read.work_options.claims])
    description_read = description_read.model_copy(update={field: Fact(unread_cause="read_failed") for field in failed})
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
    assert [(claim.value.mode, (claim.value.hiring_area or [None])[0])
            for claim in description_read.work_options.claims] == DESCRIPTIONS[description][2]
    assert result.outcome == expected(board, description, search), result
    certain = BOARDS[board][1] + DESCRIPTIONS[description][2]
    if place := published.get("work_location"):
        assert any(place["arrangement"] == mode and (area is None or place["places"] == [COUNTRIES["names"][area]])
                   for mode, area in certain), place
    else:
        assert not certain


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
                       [remote("This is a remote position open to candidates in Canada.", "CA")], "CA", ["remote"],
                       "continue"),
    "compensation-and-benefits": ("greenhouse", {},
                                  "Build things.\nCompensation & Benefits\n- Competitive salary\n"
                                  "- We operate on a hybrid work model", [hybrid("We operate on a hybrid work model")],
                                  "DE", ["remote"], "excluded"),
    "lone-equity-line": ("greenhouse", {}, "What we offer\nHealth insurance\nEquity\nWe operate on a hybrid work model",
                         [hybrid("We operate on a hybrid work model")], "DE", ["remote"], "excluded"),
    "next-section": ("greenhouse", label("Remote"),
                     "Compensation\nThe range is $150,000 - $180,000.\n\nThis role is fully remote within Canada.",
                     [remote("This role is fully remote within Canada.", "CA")], "US", ["remote"], "excluded"),
    # The mode words are one table for labels and descriptions; a quote copied without its hyphen still grounds.
    "home-based-label": ("workday", workday("Home-based, United Kingdom"), BUILD, [], "GB", ["remote"], "continue"),
    "home-based-elsewhere": ("workday", workday("Home-based, United Kingdom"), BUILD, [], "BR", ["remote"],
                             "excluded"),
    "homeoffice": ("greenhouse", label("Berlin, Germany"),
                   "Die Stelle ist zu 100% im Homeoffice innerhalb Deutschlands möglich.",
                   [remote("Die Stelle ist zu 100% im Homeoffice innerhalb Deutschlands möglich.")], "DE", ["remote"],
                   "continue"),
    "hyphen-dropped": ("greenhouse", label("Berlin, Germany"), "This role is fully-remote within Germany.",
                       [remote("This role is fully remote within Germany.", "DE")], "DE", ["remote"], "continue"),
    "repeated-site": ("greenhouse", label("Campinas, Brazil"), "Join us in Campinas, Brazil.",
                      [{"mode": None, "countries": ["BR"], "hiring_area": ["BR"], "quote": "Join us in Campinas, Brazil."}],
                      "BR", ["remote"], "excluded"),
    # A place is in a known country only when it reads cleanly.
    "mode-inside-place": ("greenhouse", label("100% Remote, Brazil"), BUILD, [], "BR", ["remote"], "continue"),
    "unread-mode-field": ("workday", {"jobPostingInfo": {"location": "Toronto, Ontario, Canada",
                                                         "remoteType": "Flexible"}}, BUILD, [], "CA", ["remote"],
                          "continue"),
    "georgia-state": ("greenhouse", label("Atlanta, Georgia"), BUILD, [], "US", [], "continue"),
    "georgia-in-a-list": ("greenhouse", label("Georgia, Armenia"), BUILD, [], "GE", ["onsite"], "continue"),
    "georgia-in-description": ("greenhouse", {}, "This is a fully remote position open to residents of Georgia.",
                               [remote("This is a fully remote position open to residents of Georgia.")],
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
    "office-unqualified-city": ("greenhouse", {}, "Hybrid in our Santa Clara, Bay Area office.",
                                [hybrid("Hybrid in our Santa Clara, Bay Area office.")
                                 | {"worksites": ["Santa Clara, Bay Area"]}], "US", ["hybrid"], "continue"),
    "office-city-the-board-lists-twice": ("greenhouse", label("Cambridge, MA, US | Cambridge, United Kingdom"),
                                          "Hybrid in our Cambridge office.",
                                          [hybrid("Hybrid in our Cambridge office.") | {"worksites": ["Cambridge"]}],
                                          "US", ["hybrid"], "continue"),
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
    # The reader read the same labels, so once it places the job its options replace an offer whose place no rule
    # reads, unless the offer states a mode and the reader none.
    "label-split-at-a-mode-word": ("greenhouse", label("Remote-Friendly (Travel-Required) | San Francisco, CA | Seattle, WA"),
                                   "We expect all staff to be in one of our offices at least 25% of the time.",
                                   [hybrid("Remote-Friendly (Travel-Required) | San Francisco, CA | Seattle, WA")
                                    | {"countries": ["US"], "worksites": ["San Francisco, CA", "Seattle, WA"]}],
                                   "BR", ["remote"], "excluded"),
    "remote-label-stays-without-a-read-mode": (
        "workday", workday("Virtual, Georgia, United States of America"), "Atlanta, GA",
        [{"mode": None, "countries": ["US"], "worksites": ["Atlanta, GA"], "quote": "Atlanta, GA"}], "US", ["remote"],
        "continue"),
}


@pytest.mark.parametrize("board,raw,text,option,scope", [
    ("greenhouse", label("Remote"), "Fully remote within the US (salary $100,000 per year).",
     remote("Fully remote within the US", "US"), "unknown"),
    # A read that failed to verify voids the board's exclusion, and the job is held out unread, never shown.
    ("greenhouse", label("Onsite - Austin, TX"), "Remote within Brazil.",
     remote("Fully remote within Brazil.", "BR"), "unread"),
    # A remote option whose area failed to verify is an uncertain option that fits, so the job stays shown.
    ("greenhouse", label("Onsite - Austin, TX"), "Remote within Brazil.",
     remote("Remote", "BR") | {"area_quote": "Only in Brazil"}, "unknown"),
    pytest.param("teamtailor", {"jobPosting": {
        "jobLocationType": "TELECOMMUTE",
        "jobLocation": {"address": {"addressLocality": "Austin", "addressRegion": "Latin America",
                                    "addressCountry": "US"}},
    }}, "Type: Remote", remote("TELECOMMUTE\nAustin\nLatin America\nUS", "latin america"), "unknown",
                 id="office-address-does-not-confirm-remote-hiring"),
])
def test_unconfirmed_location_evidence_leaves_the_posting_at_both_filters(board, raw, text, option, scope):
    result, card, board_read, description, *_ = run(board, raw, text, [option], "BR", ["remote"])
    assert result.outcome == "continue" and card["location_scope"] == scope
    facts = index_match.index_facts(board_read, description, PostingFacts())
    kept, confirmed = index_match.location_keys(facts)
    search = set(index_match.search_keys(Settings(residence="BR", work_arrangements=["remote"])))
    assert kept is None or search.intersection(kept)
    assert search.isdisjoint(confirmed)


@pytest.mark.parametrize("address,area,outcome,scope", [
    ("Remote from Romania", "RO", "excluded", "excluded"),
    ("Any international location (remote)", "anywhere", "continue", "eligible"),
])
def test_an_address_field_can_state_a_remote_hiring_area(address, area, outcome, scope):
    raw = {"jobPosting": {"jobLocationType": "TELECOMMUTE", "jobLocation": {"address": address}}}
    option = remote(f"TELECOMMUTE\n{address}", area)
    result, card, board_read, description, *_ = run("teamtailor", raw, "Type: Remote", [option], "BR", ["remote"])
    assert (result.outcome, card["location_scope"]) == (outcome, scope)
    facts = index_match.index_facts(board_read, description, PostingFacts())
    assert graph.check(facts, Settings(residence="BR", work_arrangements=["remote"])).outcome == outcome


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
         [hybrid("This is a hybrid role in São Paulo, Brazil.", "BR")], "BR", [],
         [{"kind": "onsite_attendance", "country": None, "cadence": "regular",
           "quote": "You must work from the office three days a week."}]),
        ("continue", ("hybrid", ["Brazil"]), "fit")),
    # An uncertain option that fits keeps the posting, and a failed details read still leaves the form to read.
    "uncertain-option-with-failed-details": (
        ("greenhouse", label("Toronto, Ontario, Canada"), "Fully remote within Brazil (salary $100,000–$120,000).",
         [remote("Fully remote within Brazil", "BR")], "BR", [], (), ("application_requirements",),
         ("application_facts", "research_facts")),
        ("continue", (None, ["Canada"]), "application_facts")),
    # A stated requirement still applies when the mode in the same sentence is uncertain.
    "form-cannot-narrow-partial-list": (
        ("greenhouse", label("Remote"), "Remote in Canada, the US or some countries in South America. US visa required.",
         [remote("Remote in Canada, the US or some countries in South America.") |
          {"countries": ["CA", "US"], "area_basis": None}], "BR", ["remote"],
         [{"kind": "work_authorization", "country": "US", "cadence": None, "quote": "US visa required."}]),
        ("continue", ("remote", []), "fit")),
    "required-office-days-beside-uncertain-mode": (
        ("greenhouse", label("Remote - Brazil"),
         "This is a hybrid role in Brazil, all employees must work from our office three days a week, "
         "and salary is $150,000.",
         [hybrid("This is a hybrid role in Brazil, all employees must work from our office three days a week",
                 "BR")], "BR", ["remote"],
         [{"kind": "onsite_attendance", "country": None, "cadence": "regular",
           "quote": "all employees must work from our office three days a week"}]),
        ("excluded", None, "assemble_result")),
    "attendance-removes-only-option": (
        ("greenhouse", label("Remote"), "You must work from our office three days a week.", [], "BR",
         ["remote", "hybrid"], [{"kind": "onsite_attendance", "country": None, "cadence": "regular",
                                "quote": "You must work from our office three days a week."}]),
        ("continue", None, "fit")),
    # The card shows the option open to the residence, not another the residence rules out.
    "option-open-to-the-residence": (
        ("greenhouse", label("Remote - United States"), "This is a hybrid role in São Paulo, Brazil.",
         [hybrid("This is a hybrid role in São Paulo, Brazil.", "BR")], "BR", []),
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


def test_splitting_statements_takes_linear_time():
    started = time.perf_counter()
    list(description_facts.statements("A. " * 20_000))
    assert time.perf_counter() - started < 0.5


def test_a_quote_repeated_on_a_long_line_is_read_quickly():
    started = time.perf_counter()
    description_facts.work_evidence("Remote", "Remote work is great. " * 2300, "remote")
    assert time.perf_counter() - started < 1

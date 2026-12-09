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
from rolewatch.eligibility import Settings
from rolewatch.posting_facts import PostingFacts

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


def expected(board, description, search):
    residence, modes = SEARCHES[search]
    allowed = modes or ANY

    def fits(mode, area):
        # A board place with no stated mode may be worked on-site or hybrid, never remote.
        return (mode in allowed if mode else bool({"hybrid", "onsite"} & set(allowed))) and area in (None, residence)

    options = [(mode, area, False) for mode, area in BOARDS[board][1]] + DESCRIPTIONS[description][2]
    # An uncertain option that could not fit the search is left out.
    options = [(mode, area) for mode, area, uncertain in options if not uncertain or fits(mode, area)]
    if not options:
        return "continue"
    # An option that names no place is the same option as one of its mode that does, which states where it hires.
    placed = {mode for mode, area in options if area}
    return "continue" if any(fits(mode, area) for mode, area in options if area or mode not in placed) else "excluded"


def run(board, raw, text, readings, residence, modes):
    board_read = board_facts(board, raw, {})
    reading = Reading.model_validate({
        "work_options": [{"hiring_area": None, "worksites": [], "attendance": None, "zone_words": None} | item
                         for item in readings],
        "application_requirements": [], "employment": {"employment_types": [], "local_payroll_only": None},
        "pay": [], "employer_hq_country": None, "required_languages": [], "role_level": None,
        "duties_and_skills": {"statements": []}, "primary_work": []})
    description_read, dropped = description_facts.ground(reading, text)
    state = {"stages": {"board_facts": board_read, "application_facts": PostingFacts(),
                        "description_facts": description_read, "research_facts": PostingFacts()}}
    settings = Settings(residence=residence, work_arrangements=modes)
    return graph.check(graph.facts_of(state), settings, graph.unconfirmed_rules(state)), board_read, description_read, \
        dropped


def screen(board, description, search):
    label, _ = BOARDS[board]
    text, readings, _ = DESCRIPTIONS[description]
    result, board_read, description_read, dropped = run(
        "greenhouse", {"location": {"name": label}} if label else {}, text, readings, *SEARCHES[search])
    assert not dropped
    return result, board_read, description_read


@pytest.mark.parametrize("board, description, search", list(itertools.product(BOARDS, DESCRIPTIONS, SEARCHES)))
def test_a_posting_is_excluded_only_when_no_stated_option_fits_the_search(board, description, search):
    result, board_read, description_read = screen(board, description, search)
    # The readers state the options the rule above is written against.
    assert [(claim.value.mode, (claim.value.hiring_area or [None])[0]) for claim in board_read.work_options.claims] \
        == BOARDS[board][1]
    assert [(claim.value.mode, (claim.value.hiring_area or [None])[0], claim.value.uncertain)
            for claim in description_read.work_options.claims] == DESCRIPTIONS[description][2]
    assert result.outcome == expected(board, description, search), result


# A description that states no way to work.
BUILD = "Build things."


def label(name):
    return {"location": {"name": name}}


def lever(name, country):
    return {"categories": {"location": name}, "country": country}


def workday(name):
    return {"jobPostingInfo": {"location": name}}


# Postings the readers once misread, each with the outcome the rule gives: board, raw, text, readings, residence,
# modes, outcome.
POSTINGS = {
    # A mode sentence that ends in an initial, or shares its line with a salary field, is a mode beside an amount.
    "initial-then-salary": ("greenhouse", label("New York, NY, United States"),
                            "Remote within the U.S. Salary: $150,000 per year.",
                            [remote("Remote within the U.S.", "U.S.")], "US", ["remote"], "continue"),
    "initial-then-pay": ("greenhouse", label("New York, NY, United States"), "100% remote in the U.S. Pay: $150,000",
                         [remote("100% remote in the U.S.", "U.S.")], "US", ["remote"], "continue"),
    "uk-initial": ("greenhouse", label("Manchester, United Kingdom"), "Fully remote in the U.K. Salary: £60,000",
                   [remote("Fully remote in the U.K.", "U.K.")], "GB", ["remote"], "continue"),
    "paren-initial": ("greenhouse", label("Seattle, WA, United States"), "Remote (U.S.) Salary: $150,000 - $170,000",
                      [remote("Remote (U.S.)", "U.S.")], "US", ["remote"], "continue"),
    "dc-hybrid": ("greenhouse", label("Remote - United States"), "Hybrid in Washington, D.C. Salary: $150,000",
                  [hybrid("Hybrid in Washington, D.C.")], "US", ["hybrid"], "continue"),
    "comma-salary": ("greenhouse", label("Remote - United States"), "Remote Brazil, Salary: $100,000",
                     [remote("Remote Brazil", "Brazil")], "BR", ["remote"], "continue"),
    "dash-salary": ("greenhouse", label("Remote - United States"), "Fully remote in Brazil — Salary: $100,000",
                    [remote("Fully remote in Brazil", "Brazil")], "BR", ["remote"], "continue"),
    # Board labels name remote work in more words than `remote`.
    "home-based-workday": ("workday", {"jobPostingInfo": {"location": "Home-based, United Kingdom"}}, BUILD,
                           [], "GB", ["remote"], "continue"),
    "home-based-elsewhere": ("workday", {"jobPostingInfo": {"location": "Home-based, United Kingdom"}},
                             BUILD, [], "BR", ["remote"], "excluded"),
    "home-based-city": ("greenhouse", label("Home Based - Munich, Germany"), BUILD, [], "DE", ["remote"],
                        "continue"),
    "work-from-home": ("greenhouse", label("Work From Home, Bangalore, India"), BUILD, [], "IN", ["remote"],
                       "continue"),
    "telecommute": ("greenhouse", label("Telecommute - Denver, CO, United States"), BUILD, [], "US",
                    ["remote"], "continue"),
    "teletrabajo": ("greenhouse", label("Teletrabajo - Madrid, Spain"), BUILD, [], "ES", ["remote"],
                    "continue"),
    "teletravail": ("greenhouse", label("Télétravail - Paris, France"), BUILD, [], "FR", ["remote"],
                    "continue"),
    "virtual": ("greenhouse", label("Virtual - Chicago, Illinois, United States"), BUILD, [], "US",
                ["remote"], "continue"),
    # A board's one country field holds for no place when a label lists places in other countries.
    "lever-toronto": ("lever", lever("San Francisco, CA; Toronto, ON, Canada", "US"), BUILD, [], "CA",
                      ["onsite", "hybrid"], "continue"),
    "lever-london-hybrid": ("lever", lever("Hybrid - New York, NY; Hybrid - London, UK", "US"), BUILD, [],
                            "GB", ["hybrid"], "continue"),
    "lever-london": ("lever", lever("New York, NY | London, UK", "US"), BUILD, [], "GB", [], "continue"),
    "lever-one-place": ("lever", lever("Atlanta, Georgia", "US"), BUILD, [], "BR", ["remote"], "excluded"),
    # A mode under a heading that may hold pay, or below a pay line, is uncertain, never dropped.
    "pay-line-above": ("greenhouse", label("Toronto, Ontario, Canada"),
                       "About the role\nBase salary: $150,000 - $180,000\n"
                       "This is a remote position open to candidates in Canada.",
                       [remote("This is a remote position open to candidates in Canada.", "Canada")], "CA", ["remote"],
                       "continue"),
    "header-block": ("greenhouse", label("Toronto, Ontario, Canada"),
                     "Location: Toronto, Canada\nSalary: CAD 120,000 - 140,000\nWork type: Remote",
                     [remote("Work type: Remote")], "CA", ["remote"], "continue"),
    "compensation-and-benefits": ("greenhouse", label("Berlin, Germany"),
                                  "Build things.\nCompensation & Benefits\n- Competitive salary\n"
                                  "- We are a fully remote company", [remote("We are a fully remote company")], "DE",
                                  ["remote"], "continue"),
    "pay-and-perks": ("greenhouse", label("Remote - United States"),
                      "Build things.\nPay & Perks\n- We operate on a hybrid work model",
                      [hybrid("We operate on a hybrid work model")], "US", ["hybrid"], "continue"),
    # An uncertain option with a stated area fits a search with no saved residence.
    "no-residence": ("greenhouse", label("Pune, India"), "Fully remote within India (salary INR 3,000,000).",
                     [remote("Fully remote within India", "India")], None, ["remote"], "continue"),
    # Remote said in other words, a US state named like a country, and Lever's one country field never place a site.
    "full-remote-paris": ("greenhouse", label("Full Remote - Paris, France"), BUILD, [], "FR", ["remote"], "continue"),
    "full-remote-spain": ("greenhouse", label("Full Remote, Spain"), BUILD, [], "ES", ["remote"], "continue"),
    "100pct-remote-brazil": ("greenhouse", label("100% Remote, Brazil"), BUILD, [], "BR", ["remote"], "continue"),
    "100pct-remoto-ar": ("greenhouse", label("100% Remoto, Argentina"), BUILD, [], "AR", ["remote"], "continue"),
    "germany-remote-eu": ("greenhouse", label("Germany, Remote (EU)"), BUILD, [], "DE", ["remote"], "continue"),
    "flexible-remote": ("greenhouse", label("Flexible / Remote, Germany"), BUILD, [], "DE", ["remote"], "continue"),
    "trabajo-remoto": ("greenhouse", label("Trabajo remoto - Bogotá, Colombia"), BUILD, [], "CO", ["remote"],
                               "continue"),
    "trabalho-remoto": ("greenhouse", label("Trabalho remoto, Brasil"), BUILD, [], "BR", ["remote"], "continue"),
    "a-distance": ("greenhouse", label("À distance - Paris, France"), BUILD, [], "FR", ["remote"], "continue"),
    "homeworking": ("greenhouse", label("Homeworking, United Kingdom"), BUILD, [], "GB", ["remote"], "continue"),
    "telework": ("greenhouse", label("Telework, Ottawa, Canada"), BUILD, [], "CA", ["remote"], "continue"),
    "distributed": ("greenhouse", label("Distributed - Berlin, Germany"), BUILD, [], "DE", ["remote"], "continue"),
    "personio-homeoffice": ("personio", {"office": "Homeoffice, Germany"}, BUILD, [], "DE", ["remote"], "continue"),
    "atlanta-georgia-any-mode": ("greenhouse", label("Atlanta, Georgia"), BUILD, [], "US", [], "continue"),
    "atlanta-georgia-onsite": ("greenhouse", label("Atlanta, Georgia"), BUILD, [], "US", ["onsite", "hybrid"],
                                       "continue"),
    "hybrid-atlanta-georgia": ("greenhouse", label("Hybrid - Atlanta, Georgia"), BUILD, [], "US", ["hybrid"],
                                       "continue"),
    "workday-atlanta-georgia": ("workday", workday("Atlanta, Georgia"), BUILD, [], "US", ["onsite"], "continue"),
    "personio-atlanta-georgia": ("personio", {"office": "Atlanta, Georgia"}, BUILD, [], "US", [], "continue"),
    "lebanon-nh": ("greenhouse", label("Lebanon, NH"), BUILD, [], "US", ["onsite"], "continue"),
    "remote-georgia": ("greenhouse", label("Remote - Georgia"), BUILD, [], "US", ["remote"], "continue"),
    "ashby-remote-atlanta-georgia": ("ashby", {"location": "Atlanta, Georgia", "workplaceType": "Remote"}, BUILD, [],
                                             "US", ["remote"], "continue"),
    "lever-sao-paulo-us": ("lever", lever("São Paulo, Brazil", "US"), BUILD, [], "BR", ["onsite"], "continue"),
    "lever-bogota-us": ("lever", lever("Bogotá, Colombia", "US"), BUILD, [], "CO", ["onsite", "hybrid"], "continue"),
    "lever-remote-brazil-us": ("lever", lever("Remote - Brazil", "US"), BUILD, [], "BR", ["remote"], "continue"),
    # A quote that also appears as a pay tier is read where it states the mode.
    "dup-quote-tier-first-line": (
        "greenhouse", label("New York, NY, United States"),
        "Remote (US): $150,000 - $180,000\n\nThis role is Remote (US) or hybrid in New York.",
        [remote("Remote (US)", "US")], "US", ["remote"], "continue"),
    "dup-quote-under-compensation": (
        "greenhouse", label("New York, NY, United States"),
        "Compensation\nRemote (US): $150,000 - $180,000\n\nAbout the role\nLocation: Remote (US)",
        [remote("Remote (US)", "US")], "US", ["remote"], "continue"),
    # A time zone or 401k is no amount, and a heading that is not pay alone leaves a mode certain.
    "401k-reads-as-amount": ("greenhouse", {}, "This is a remote role in the US with 401k PTO and equity.",
                                     [remote("This is a remote role in the US with 401k PTO and equity.", "US")],
                                     "BR", ["remote"], "excluded"),
    "E-hours-EST-reads-as-amount": ("greenhouse", {}, "Fully remote within LATAM, working 0900-1700 EST.",
                                          [remote("Fully remote within LATAM, working 0900-1700 EST.", "LATAM")],
                                          "US", ["remote"], "excluded"),
    "stripped-bullet-is-pay-heading": (
        "greenhouse", {}, "What we offer\nCompetitive pay\nThis is a fully remote position within Canada.",
        [remote("This is a fully remote position within Canada.", "Canada")], "US", ["remote"], "excluded"),
    "rule6-hybrid-under-comp-benefits": (
        "greenhouse", {},
        "Build things.\nCompensation & Benefits\n- Competitive salary\n- We operate on a hybrid work model",
        [hybrid("We operate on a hybrid work model")], "DE", ["remote"], "excluded"),
    "rule6-hybrid-under-salary-benefits": (
        "greenhouse", {}, "Build things.\nSalary and benefits\n- 30 days holiday\n"
                          "- Hybrid working: 2 days a week in our Lisbon office",
        [hybrid("Hybrid working: 2 days a week in our Lisbon office")], "PT", ["remote"], "excluded"),
    # Two countries in a comma list are both the hiring area.
    "remote-two-countries": ("greenhouse", label("Remote - Canada, United States"), BUILD, [], "CA", ["remote"],
                             "continue"),
    "two-countries-any-mode": ("greenhouse", label("Canada, United States"), BUILD, [], "CA", [], "continue"),
    # Remote work said in other languages or copied without its hyphen keeps a remote search.
    "homeoffice": ("greenhouse", label("Berlin, Germany"),
                   "Die Stelle ist zu 100% im Homeoffice innerhalb Deutschlands möglich.",
                   [remote("Die Stelle ist zu 100% im Homeoffice innerhalb Deutschlands möglich.")], "DE", ["remote"],
                   "continue"),
    "telework-anywhere": ("greenhouse", label("Ottawa, Ontario, Canada"),
                 "This position is eligible for full-time telework anywhere in Canada.",
                 [remote("This position is eligible for full-time telework anywhere in Canada.", "Canada")], "CA",
                 ["remote"], "continue"),
    "hyphen-dropped": ("greenhouse", label("Berlin, Germany"), "This role is fully-remote within Germany.",
                       [remote("This role is fully remote within Germany.", "Germany")], "DE", ["remote"], "continue"),
    # A currency after the amount still makes a pay tier label.
    "tier-above-trailing-code": ("greenhouse", label("Remote"), "Remote, United States:\n150,000 - 180,000 USD",
                                 [remote("Remote, United States", "United States")], "CA", ["remote"], "continue"),
    "tier-above-trailing-euro": ("greenhouse", label("Remote"), "Remote Germany:\n60.000 € - 70.000 €",
                                 [remote("Remote Germany", "Germany")], "ES", ["remote"], "continue"),
    "tier-trailing-code": ("greenhouse", label("Berlin, Germany"), "Remote Germany: 60.000 - 70.000 EUR",
                           [remote("Remote Germany", "Germany")], "DE", ["remote"], "excluded"),
    # Georgia in a description may be the state.
    "georgia-in-description": ("greenhouse", {}, "This is a fully remote position open to residents of Georgia.",
                               [remote("This is a fully remote position open to residents of Georgia.", "Georgia")],
                               "US", ["remote"], "continue"),
    # A label's own mode beside a posting-wide one is another option.
    "secondary-remote-place": ("ashby", {"location": "New York, NY, United States", "workplaceType": "Hybrid",
                                         "secondaryLocations": [{"location": "Remote - Canada"}]}, BUILD, [], "CA",
                               ["remote"], "continue"),
    "metadata-hybrid-remote-place": ("greenhouse", {"location": {"name": "Remote - Canada; New York, NY"},
                                                    "metadata": [{"name": "Workplace Type", "value": "Hybrid"}]},
                                     BUILD, [], "CA", ["remote"], "continue"),
    # A pay heading counts only for its own section, and a lone benefit is no heading.
    "lone-equity-line": ("greenhouse", {}, "What we offer\nHealth insurance\nEquity\nWe operate on a hybrid work model",
                         [hybrid("We operate on a hybrid work model")], "DE", ["remote"], "excluded"),
    "heading-in-earlier-section": ("greenhouse", label("Remote"),
                                   "Compensation\nThe range is $150,000-$180,000.\n\n"
                                   "How and where we work at Acme Corporation today\n"
                                   "This role is remote within Canada only.",
                                   [remote("This role is remote within Canada only.", "Canada")], "US", ["remote"],
                                   "excluded"),
}


@pytest.mark.parametrize("name", POSTINGS)
def test_postings_once_misread(name):
    *posting, outcome = POSTINGS[name]
    result, board_read, description_read, _ = run(*posting)
    assert result.outcome == outcome, (result, board_read.work_options, description_read.work_options)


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

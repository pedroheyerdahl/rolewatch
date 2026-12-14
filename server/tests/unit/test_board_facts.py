import json
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

import pytest

from rolewatch import index_store, index_version
from rolewatch.boards import ADAPTERS, posting_employment, posting_location, stored_shape
from rolewatch.boards.facts import MAPPINGS, board_facts, board_inputs
from rolewatch.employer_names import stated_name
from rolewatch.eligibility import Settings, check
from rolewatch.countries import REGIONS
from tests.citations import quotes_cited_fields, text_at
from tests.saved_feeds import ATS_FEEDS, saved_feed

POSTING = {"company": "Acme"}


def summary(facts):
    """Each stated fact as compact values, and each unread fact as its cause."""
    def value(item):
        item = item.value
        if hasattr(item, "worksites"):
            return item.mode, item.hiring_area, item.worksites
        if hasattr(item, "currency"):
            return item.minimum, item.maximum, item.currency, item.period, item.market
        return item
    return {name: [value(item) for item in fact.claims] or fact.unread_cause
            for name, fact in facts if fact.claims or fact.unread_cause}


def ashby_tier(low, high, currency="USD", interval="1 YEAR", **tier):
    return {**tier, "components": [{"compensationType": "Salary", "minValue": low, "maxValue": high,
                                    "currencyCode": currency, "interval": interval}]}


def schema_job(**job):
    return {"jobPosting": {"@type": "JobPosting", **job}}


SCHEMA_JOB = schema_job(
    jobLocationType="TELECOMMUTE", employmentType=["FULL_TIME", "CONTRACTOR"],
    applicantLocationRequirements=[{"@type": "Country", "name": "Brazil"}, {"@type": "Country", "name": "Mexico"}],
    jobLocation=[{"address": {"addressLocality": "São Paulo", "addressCountry": "BR"}}, {"address": "London, UK"}],
    baseSalary={"currency": "USD", "value": {"minValue": 90000, "maxValue": 120000, "unitText": "YEAR"}},
)
SCHEMA_FACTS = {
    "work_options": [("remote", ["BR", "MX"], []), (None, ["BR", "GB"], ["São Paulo, BR", "London, UK"])],
    "employment_types": ["full-time", "contract"],
    "pay": [(Decimal(90000), Decimal(120000), "USD", "annual", None)],
}
WEB_LOCATION = {"work_options": [("remote", ["PT"], [])]}

# For each board kind, a payload with every field the board can publish and the facts it states.
FULL = {
    "ashby": ({
        "workplaceType": "Hybrid", "isRemote": True, "employmentType": "FullTime",
        "location": "Lisbon", "address": {"postalAddress": {"addressCountry": "Portugal"}},
        "secondaryLocations": [{"location": "Spain", "address": {"postalAddress": {"addressCountry": "Spain"}}}],
        "compensation": {"compensationTiers": [ashby_tier(60000, 80000, "EUR", tierSummary="€60K – €80K"),
                                               ashby_tier(3, 4, title="Brazil")]},
    }, {
        "work_options": [("hybrid", ["ES", "PT"], ["Lisbon, PT"])], "employment_types": ["full-time"],
        "pay": [(Decimal(60000), Decimal(80000), "EUR", "annual", None),
                (Decimal(3), Decimal(4), "USD", "annual", ["BR"])],
    }),
    "lever": ({
        "workplaceType": "remote", "country": "BR",
        "categories": {"location": "Remote - Brazil", "allLocations": ["Remote - Brazil", "Argentina"],
                       "commitment": "Full-time"},
        "salaryRange": {"min": 5000, "max": 7000, "currency": "USD", "interval": "per-month-salary"},
    }, {
        "work_options": [("remote", ["BR", "AR"], [])], "employment_types": ["full-time"],
        "pay": [(Decimal(5000), Decimal(7000), "USD", "monthly", None)],
    }),
    "greenhouse": ({
        "location": {"name": "Toronto, ON; Remote - Canada"},
        "metadata": [{"name": "Workplace Type", "value": "Remote"}, {"name": "Type of contract", "value": "Contractor"}],
        "pay_input_ranges": [{"min_cents": 10000000, "max_cents": 12000000, "currency_type": "CAD", "title": "Canada"}],
    }, {
        "work_options": [("remote", ["CA"], ["Toronto, ON"])], "employment_types": ["contract"],
        "pay": [(Decimal(100000), Decimal(120000), "CAD", None, ["CA"])],
    }),
    "workable": ({
        "telecommuting": True, "locations": [{"country": "Colombia", "countryCode": "CO", "city": "", "region": ""}],
    }, {"work_options": [("remote", ["CO"], [])]}),
    "workday": ({"jobPostingInfo": {
        "location": "Austin, TX", "remoteType": "Hybrid", "jobRequisitionLocation": {"country": {"alpha2Code": "US"}},
        "additionalLocations": ["Remote - Canada", "Denver, CO"], "timeType": "Full time",
    }}, {
        # The remote type describes only the primary location. Denver states no mode.
        "work_options": [("hybrid", ["US"], ["Austin, TX, US"]), ("remote", ["CA"], []), (None, ["US"], ["Denver, CO"])],
        "employment_types": ["full-time"],
    }),
    "breezy": ({"locations": [{"name": "Bogotá", "country": {"name": "Colombia", "id": "CO"}, "is_remote": True}]},
               {"work_options": [("remote", ["CO"], ["Bogotá, CO"])]}),
    "codelitt": ({"place_labels": ["Remote (Brazil)"]}, {"work_options": [("remote", ["BR"], [])]}),
    # An employer field wins over a generic remote flag.
    "smartrecruiters": ({
        "location": {"city": "Madrid", "country": "es", "remote": True, "hybrid": False, "fullLocation": "Madrid, Spain"},
        "customField": [{"fieldLabel": "Role Type", "valueLabel": "Office"}],
        "typeOfEmployment": {"label": "Part-time"}, "language": {"code": "es"},
    }, {
        "work_options": [("onsite", ["ES"], ["Madrid, Spain"])], "employment_types": ["part-time"], "language": ["es"],
    }),
    **{kind: (SCHEMA_JOB, SCHEMA_FACTS) for kind in ("strider", "agileengine", "howdy", "icims", "jsonld")},
    # Teamtailor fills the applicant requirement with the employer's own country, so the worksites state the area.
    "teamtailor": (SCHEMA_JOB, {**SCHEMA_FACTS, "work_options": [("remote", ["BR", "GB"], ["São Paulo, BR", "London, UK"])]}),
    # The employment services' labels are Swedish and French, so only their places are board facts.
    "jobtech": ({"workplace_address": {"municipality": "Järfälla", "region": "Stockholms län", "country": "Sverige"},
                 "working_hours_type": {"label": "Heltid"}},
                {"work_options": [(None, ["SE"], ["Järfälla, Stockholms län, Sverige, SE"])]}),
    "forem": ({"lieuxtravaillocalite": ["Namur", "NAMUR"], "lieuxtravailregion": ["Province de Namur"],
               "lieuxtravailregionnuts": ["BE", "BE35"], "typecontrat": "CDI"},
              {"work_options": [(None, ["BE"], ["Namur, BE"])]}),
    "recruitee": ({
        "remote": False, "hybrid": True, "on_site": False, "employment_type_code": "fulltime_permanent",
        "locations": [{"name": "Utrecht", "country": "Netherlands", "country_code": "NL"},
                      {"name": "Bosnia and Herzegovina", "country": "Bosnia and Herzegovina", "country_code": "BA"}],
        "salary": {"min": "100000", "max": "120000", "period": "year", "currency": "EUR"},
    }, {
        "work_options": [("hybrid", ["BA", "NL"], ["Utrecht, NL"])], "employment_types": ["full-time"],
        "pay": [(Decimal(100000), Decimal(120000), "EUR", "annual", None)],
    }),
    "personio": ({
        "office": "Berlin", "additionalOffices": ["Munich"], "employmentType": "permanent", "timeType": "full-time",
        "salaryInformation": {"min": "50000", "max": "70000", "currencyCode": "EUR", "type": "yearly"},
    }, {
        "work_options": [(None, ["DE"], ["Berlin", "Munich"])], "employment_types": ["full-time"],
        "pay": [(Decimal(50000), Decimal(70000), "EUR", "annual", None)],
    }),
    "pinpoint": ({
        "workplace_type": "onsite", "location": {"name": "Poole", "city": "Poole"},
        "employment_type": "fixed_term_full_time", "compensation_visible": True,
        "compensation": "£30,000 - £35,000 / year", "compensation_minimum": 30000.0, "compensation_maximum": 35000.0,
        "compensation_currency": "GBP", "compensation_frequency": "year",
    }, {
        "work_options": [("onsite", ["GB"], ["Poole"])], "employment_types": ["full-time", "temporary"],
        "pay": [(Decimal(30000), Decimal(35000), "GBP", "annual", None)],
    }),
    "bamboohr": ({
        "isRemote": True, "locationType": "0", "employmentStatusLabel": "Full-Time",
        "atsLocation": {"city": "Boston", "state": "Massachusetts", "country": "United States"},
    }, {
        # The older remote flag disagrees with the location type, and both are the board's own fields.
        "work_options": [("onsite", ["US"], ["Boston, Massachusetts, United States"]),
                         ("remote", ["US"], ["Boston, Massachusetts, United States"])],
        "employment_types": ["full-time"],
    }),
    "rippling": ({
        "locations": [{"name": "Remote (United States)", "countryCode": "US", "workplaceType": "REMOTE"}],
        # The adapter saves the label of Rippling's employment type.
        "employmentType": "SALARIED_FT",
        "payRangeDetails": [{"rangeStart": 80, "rangeEnd": 100, "currency": "USD", "frequency": "HOURLY",
                             "location": "Remote (United States)"}],
    }, {
        "work_options": [("remote", ["US"], [])], "employment_types": ["full-time"],
        "pay": [(Decimal(80), Decimal(100), "USD", "hourly", ["US"])],
    }),
    "oracle": ({"requisition": {
        # A tenant's own name for Oracle's on-site code.
        "WorkplaceType": "Work From Office", "PrimaryLocation": "Dublin", "PrimaryLocationCountry": "IE",
        "secondaryLocations": [{"Name": "Cork", "CountryCode": "IE"}], "JobSchedule": "Full time",
    }}, {"work_options": [("onsite", ["IE"], ["Dublin, IE", "Cork, IE"])], "employment_types": ["full-time"]}),
    "taleo": ({"place_labels": ["Remote - Portugal"]}, WEB_LOCATION),
    "successfactors": ({"description": "Role"}, {}),
    "web": ({"place_labels": ["Remote - Portugal"]}, WEB_LOCATION),
    "extracted": ({"place_labels": ["Remote - Portugal"]}, WEB_LOCATION),
}


def test_every_board_kind_has_a_fact_mapping():
    assert MAPPINGS.keys() == ADAPTERS.keys() | {"web", "extracted"}
    assert FULL.keys() == MAPPINGS.keys()
    # A kind without a mapping, such as a page saved under a `web:` key, reads as a labelled page.
    assert board_facts("unlisted", FULL["web"][0], POSTING) == board_facts("web", FULL["web"][0], POSTING)


@pytest.mark.parametrize("kind", FULL)
def test_each_board_turns_every_field_it_publishes_into_facts(kind):
    raw, expected = FULL[kind]
    facts = board_facts(kind, raw, POSTING)
    assert summary(facts) == {"employer": ["Acme"], **expected}
    assert board_facts(kind, board_inputs(kind, raw), POSTING) == facts


@pytest.mark.parametrize("kind", FULL)
def test_an_empty_payload_states_nothing_and_a_missing_one_leaves_the_board_facts_unread(kind):
    assert all(fact.state == "unstated" for _, fact in board_facts(kind, {}, {}))
    assert summary(board_facts(kind, None, POSTING)) == {"employer": ["Acme"],
                                                          **dict.fromkeys(FULL[kind][1], "read_failed")}


def test_a_smartrecruiters_hybrid_flag_wins_over_an_employer_home_field():
    raw = {"location": {"city": "São Paulo", "country": "br", "remote": False, "hybrid": True, "fullLocation": "São Paulo, Brazil"},
           "customField": [{"fieldLabel": "Role Type", "valueLabel": "Home"}]}
    assert [mode for mode, *_ in summary(board_facts("smartrecruiters", raw, POSTING))["work_options"]] == ["hybrid"]


@pytest.mark.parametrize(("workplace", "label", "country", "options"), [
    # The board's own country code in a label is that country, not a US state: `NL` is not Newfoundland.
    ("onsite", "Almere, NL", "NL", [("onsite", ["NL"], ["Almere, NL"])]),
    # A placeholder workplace states no mode, so it leaves the places in their countries.
    ("unspecified", "Bangalore, Karnataka, India", "IN", [(None, ["IN"], ["Bangalore, Karnataka, India"])]),
    # A region numbered into hiring groups is the region, which holds the board's country.
    ("remote", "LatAm 2", "CO", [("remote", REGIONS["latam"], [])]),
])
def test_a_lever_location_reads_beside_its_country_field(workplace, label, country, options):
    raw = {"workplaceType": workplace, "country": country, "categories": {"location": label}}
    assert summary(board_facts("lever", raw, POSTING))["work_options"] == options


@pytest.mark.parametrize(("location", "options"), [
    # A building after the city drops; a street address reads as its city and state; a spaced dash separates parts.
    ("Chicago-Accenture-Tower-Corp", [(None, ["US"], ["Chicago"])]),
    ("120-Cleghorn-Blvd-Madison-AL-35758-8806", [(None, ["US"], ["Madison, AL"])]),
    ("IN---Kokomo", [(None, ["US"], ["IN, Kokomo"])]),
    ("Cluj-Napoca", [(None, ["RO"], ["Cluj-Napoca"])]),
    ("Remote-USA", "remote"),
])
def test_a_workday_job_whose_fields_name_no_place_reads_the_place_its_url_names(location, options):
    raw = {"jobPostingInfo": {"title": "Engineer", "jobReqId": "R1"}}
    url = f"https://acme.wd1.myworkdayjobs.com/careers/job/{location}/Engineer_R1"
    options_read = summary(board_facts("workday", raw, {**POSTING, "url": url}))["work_options"]
    assert options_read == options if isinstance(options, list) else [mode for mode, *_ in options_read] == [options]
    # An unfamiliar remote type preserves the country read from the URL.
    unread = {"jobPostingInfo": {**raw["jobPostingInfo"], "remoteType": "Hybrid/Remote"}}
    city = url.replace(f"/{location}/", "/Bengaluru/")
    assert summary(board_facts("workday", unread, {**POSTING, "url": city}))["work_options"] == [(None, ["IN"], ["Bengaluru"])]
    # A URL with no location names none, nor does a job-shaped query string.
    assert board_facts("workday", raw, {**POSTING, "url": url.replace(f"/{location}", "")}).work_options.state == "unstated"
    queried = url.replace(f"/{location}", "") + "?from=/job/Paris/Engineer_R1"
    assert board_facts("workday", raw, {**POSTING, "url": queried}).work_options.state == "unstated"


@pytest.mark.parametrize(("value", "mode"), [
    ("Hybrid Position", "hybrid"), ("Hybrid Working", "hybrid"), ("On-site with Flexibility", "onsite"),
    ("Partially remote", "hybrid"), ("Hybrid/Remote", None), ("Flexible", None),
])
def test_a_mode_field_value_names_the_one_mode_its_words_name(value, mode):
    raw = {"jobPostingInfo": {"title": "Engineer", "location": "Buffalo, NY", "remoteType": value,
                              "country": {"alpha2Code": "US", "descriptor": "United States of America"}}}
    options = summary(board_facts("workday", raw, POSTING))["work_options"]
    assert options == [(mode, ["US"], ["Buffalo, NY, US"])]


def test_a_workday_url_place_keeps_the_payload_country_and_a_region_after_a_mode_word():
    # A city the payload country contradicts reads as it would in the location field, in no known country.
    raw = {"jobPostingInfo": {"title": "Engineer", "country": {"alpha2Code": "US", "descriptor": "United States"}}}
    url = "https://acme.wd1.myworkdayjobs.com/careers/job/{}/Engineer_R1"
    from_url = summary(board_facts("workday", raw, {**POSTING, "url": url.format("Bengaluru")}))["work_options"]
    in_field = {"jobPostingInfo": {**raw["jobPostingInfo"], "location": "Bengaluru"}}
    assert from_url == summary(board_facts("workday", in_field, POSTING))["work_options"] == [(None, None, ["Bengaluru"])]
    europe = summary(board_facts("workday", {"jobPostingInfo": {}}, {**POSTING, "url": url.format("Remote-Europe")}))
    assert [(mode, "DE" in areas) for mode, areas, _ in europe["work_options"]] == [("remote", True)]


def test_a_placeless_remote_location_keeps_a_remote_option_open_to_any_country():
    raw = {"locations": [{"name": "Remote", "is_remote": True},
                         {"name": "Toronto", "country": {"name": "Canada", "id": "CA"}, "is_remote": True}]}
    assert summary(board_facts("breezy", raw, POSTING))["work_options"] == [("remote", None, ["Toronto, CA"])]


@pytest.mark.parametrize("kind, raw, named", [
    ("lever", {"workplaceType": "remote", "categories": {"location": "LATAM, US", "allLocations": ["LATAM", "US"]}}, "US"),
    ("ashby", {"workplaceType": "Remote", "location": "Americas", "secondaryLocations": [{"location": "United States"}]}, "US"),
    # A region list joined by `and` or `/`, as ClickHouse writes it.
    ("ashby", {"workplaceType": "Remote", "location": "NAMER and LatAm"}, "US"),
    ("ashby", {"workplaceType": "Remote", "location": "US/Brazil"}, "US"),
    # A country whose name has `and` in it stays one country.
    ("ashby", {"workplaceType": "Remote", "location": "LATAM, Trinidad and Tobago"}, "TT"),
    ("ashby", {"workplaceType": "Remote", "location": "US, Canada, & Latin America"}, "US"),
    ("ashby", {"workplaceType": "Remote", "location": "United States, Canada, & Brazil"}, "US"),
    # `or`, `+` and `within` list places too, and a region may be named by its adjective.
    ("ashby", {"workplaceType": "Remote", "location": "Remote - US or Brazil"}, "US"),
    ("ashby", {"workplaceType": "Remote", "location": "US + Brazil"}, "US"),
    ("ashby", {"workplaceType": "Remote", "location": "Remote (within Latin America)"}, "AR"),
    ("ashby", {"workplaceType": "Remote", "location": "Latin American"}, "AR"),
    # Lever's one country field, inside the region its label names, agrees with it.
    ("lever", {"workplaceType": "remote", "country": "AR", "categories": {"location": "Latam"}}, "AR"),
])
def test_a_region_beside_a_country_keeps_the_region_in_the_hiring_area(kind, raw, named):
    """A board listing `LATAM` and `US` hires in both, not only in the country it names outright."""
    [option] = board_facts(kind, raw, POSTING).work_options.claims
    assert {"BR", named} <= set(option.value.hiring_area)


@pytest.mark.parametrize("title, area", [
    # A board that lists a posting once per city states one of its places; the title states the rest.
    ("Data Engineer (Azure) - Remote, Latin America", "BR"),
    # A place inside the others narrows them; places that do not nest are all stated.
    ("Data Engineer - Remote - Latin America", "BR"),
    ("Engineer (Remote) - EMEA", "DE"),
    ("Data Engineer - Remote - LATAM - Argentina", "AR"),
    ("Partner Manager - Japan - Remote (US)", "JP"),
    ("Data Engineer - Remote - Trinidad and Tobago", "TT"),
    # A joining word is a whole word: Ecuador and Andorra keep theirs.
    ("Data Engineer - Remote - Ecuador", "EC"),
    ("Data Engineer - Remote, Andorra", "AD"),
    # A place the reader cannot resolve beside the suffix, or a bare `Global`, may change it, so it states nothing.
    ("Data Engineer - Remote - US - London", None),
    ("Data Engineer - Remote - LATAM (excluding Brazil)", None),
    ("Head of Sales - Global - Remote", None),
    # A title part needs a mode and only countries or regions: `AI/ML` and a mode-like word are no hiring area.
    ("Senior Software Engineer (Backend) - AI/ML", None),
    ("Remote Sensing Engineer - Brazil", None),
    # A mode with no place is an option with no area of its own.
    ("Data Analyst (Remoto)", "unplaced"),
])
def test_a_title_that_names_a_mode_and_a_region_is_a_work_option_of_its_own(title, area):
    raw = {"workplaceType": "remote", "country": "CL", "categories": {"location": "Valparaíso, Chile"}}
    [board, *titled] = board_facts("lever", raw, {"title": title}).work_options.claims
    assert board.value.hiring_area == ["CL"]
    assert [(item.ref, item.value.mode, area in (item.value.hiring_area or ["unplaced"])) for item in titled] == (
        [("title", "remote", True)] if area else [])
    assert area != "AR" or titled[0].value.hiring_area == ["AR"]


@pytest.mark.parametrize("title, options", [
    # Each option keeps its own mode and place.
    ("Data Engineer - Hybrid, US | Remote, Brazil", {("hybrid", "US"), ("remote", "BR")}),
    ("Brazil - Remote | US - Hybrid - Data Engineer", {("remote", "BR"), ("hybrid", "US")}),
    ("Data Engineer - Mexico (Hybrid) or Brazil (Hybrid)", {("hybrid", "MX"), ("hybrid", "BR")}),
    ("Data Engineer - Remote Mexico, Hybrid (Latin America)", {("remote", "MX"), ("hybrid", "BR")}),
    ("Data Engineer - Remote Anywhere - Hybrid, US", {("remote", "anywhere"), ("hybrid", "US")}),
    # An option the reader cannot read may hold another place, so the title states nothing.
    ("Data Engineer - Remote (Mexico) | 100% Remote India", set()),
    # A common abbreviation, such as UAE, reads as its country.
    ("Software Engineer - Remote (UAE) | Remote (Saudi Arabia)", {("remote", "AE"), ("remote", "SA")}),
    # Places a pipe parts are alternatives, so none narrows the other; a worldwide place is never narrowed.
    ("Data Engineer - Brazil | Remote - LATAM", {("remote", "AR")}),
    ("Data Engineer - US | Remote Anywhere", {("remote", "anywhere")}),
])
def test_a_title_offering_several_options_keeps_each_mode_with_its_place(title, options):
    claims = board_facts("lever", {"workplaceType": "remote", "country": "CL", "categories": {"location": "Chile"}},
                         {"title": title}).work_options.claims[1:]
    assert options <= {(item.value.mode, country) for item in claims for country in (
        [item.value.hiring_area] if item.value.hiring_area == "anywhere" else item.value.hiring_area)}
    assert bool(claims) == bool(options)


@pytest.mark.parametrize("raw, title, outcome", [
    # A title option that fits the search keeps a job the board would hide, with a flag.
    ({"workplaceType": "hybrid", "country": "US", "categories": {"location": "Austin, TX"}},
     "Data Engineer - Hybrid, US | Remote, Brazil", "continue"),
    ({"workplaceType": "remote", "country": "US", "categories": {"location": "Austin, TX"}},
     "Data Engineer - Remote, US", "excluded"),
    # A title option never hides a job on its own.
    ({"workplaceType": "remote", "categories": {"location": "Remote"}}, "Data Engineer - Remote, US", "continue"),
    # One with no place takes the board's places, as an unplaced remote option does.
    ({"country": "BR", "categories": {"location": "São Paulo"}}, "Data Analyst (Remoto)", "continue"),
    ({"country": "US", "categories": {"location": "Austin, TX"}}, "Data Analyst (Remote)", "excluded"),
])
def test_a_title_option_can_keep_a_job_but_never_hides_one(raw, title, outcome):
    result = check(board_facts("lever", raw, {"title": title}), Settings(residence="BR", work_arrangements=["remote"]))
    assert result.outcome == outcome
    assert outcome == "excluded" or "Brazil" not in title or result.unknowns


def test_a_title_never_stands_in_for_a_board_read_that_failed():
    facts = board_facts("lever", {"categories": "Remote"}, {"title": "Engineer - Remote, US"})
    assert (facts.work_options.unread_cause, facts.work_options.claims) == ("read_failed", [])


def test_rippling_detail_locations_are_worksites_when_the_listing_has_none():
    facts = board_facts("rippling", {"locations": [], "workLocations": ["Austin, Texas"]}, POSTING)
    assert [(item.value.worksites, item.ref) for item in facts.work_options.claims] == [(["Austin, Texas"],
                                                                                         "workLocations[0]")]


def test_a_malformed_field_fails_only_the_facts_that_read_it():
    facts = board_facts("lever", {"workplaceType": "remote", "categories": "Remote"}, POSTING)
    assert summary(facts) == {"employer": ["Acme"], "work_options": "read_failed", "employment_types": "read_failed"}
    facts = board_facts("lever", {"workplaceType": "remote", "salaryRange": "USD 5,000"}, POSTING)
    assert summary(facts) == {"employer": ["Acme"], "work_options": [("remote", None, [])], "pay": "read_failed"}
    for kind, raw in (("rippling", {"payRangeDetails": True}), ("recruitee", {"salary": "USD 5,000"})):
        assert summary(board_facts(kind, raw, POSTING)) == {"employer": ["Acme"], "pay": "read_failed"}


@pytest.mark.parametrize("label, options", [
    # A Remote entry with no place states no hiring area. The other entry is a location with no stated mode.
    ("Canada | Remote", [("remote", None, []), (None, ["CA"], [])]),
    ("Burlington, MA | Hybrid", [("hybrid", ["US"], ["Burlington, MA"])]),
    ("Hybrid", [("hybrid", None, [])]),
    ("US Remote", [("remote", ["US"], [])]),
    ("Remote - Worldwide", [("remote", "anywhere", [])]),
    ("Remote - LATAM", [("remote", REGIONS["latam"], [])]),
    # A comma, or an `or`, separates entries when each names its own mode.
    ("LATAM (Remote), US (Remote)", [("remote", [*REGIONS["latam"], "US"], [])]),
    ("Remote, US or Remote, Ontario, Canada", [("remote", ["US", "CA"], ["Ontario, Canada"])]),
    # A three-letter country code names its country.
    ("CZE - Remote", [("remote", ["CZ"], [])]),
    # So does a two-letter one, unless it is a US state or Canadian province.
    ("Remote - MX", [("remote", ["MX"], [])]),
    # A country's official name reads as its short one, and a department listed as a location names no place.
    ("Remote - United States of America", [("remote", ["US"], [])]),
    ("Warsaw - Poland | G&A", [(None, ["PL"], ["Warsaw - Poland"])]),
    ("Remote - DE&FR", [("remote", ["DE", "FR"], [])]),
    ("Remote - CA", [("remote", None, ["CA"])]),
    # `OR` is Oregon, not a joining `or`.
    ("Hybrid - Portland, OR", [("hybrid", ["US"], ["Portland, OR"])]),
    ("Austin, TX; Denver, CO", [(None, ["US"], ["Austin, TX", "Denver, CO"])]),
    # A list inside brackets is places, each under the text around the brackets.
    ("United States (Austin, TX; Bay Area, CA; NYC)",
     [(None, ["US"], ["Austin, TX, United States", "Bay Area, CA, United States", "NYC, United States"])]),
    ("Remote (Austin, TX; Toronto, ON)", [("remote", ["US", "CA"], ["Austin, TX", "Toronto, ON"])]),
    # A city with no country is in the country of the most populous city of that name, and a state name after a
    # city is the state when the city is there.
    ("Lisbon | Remote", [("remote", None, []), (None, ["PT"], ["Lisbon"])]),
    # A place that still holds a mode word the label does not read is in no known country.
    ("Lisbon (Remote friendly)", [(None, None, ["Lisbon (Remote friendly)"])]),
    ("São Paulo (Remote friendly), Brazil", [(None, None, ["São Paulo (Remote friendly), Brazil"])]),
    ("Atlanta, Georgia", [(None, ["US"], ["Atlanta, Georgia"])]),
    ("Athens, Georgia, USA", [(None, ["US"], ["Athens, Georgia, USA"])]),
    ("Athens, Georgia", [(None, ["US"], ["Athens, Georgia"])]),
    ("Tbilisi, Georgia", [(None, ["GE"], ["Tbilisi, Georgia"])]),
    ("Georgia", [(None, None, ["Georgia"])]),
    ("Remote - London, Ohio", [("remote", ["US"], ["London, Ohio"])]),
    ("Remote - Ontario", [("remote", ["CA"], ["Ontario"])]),
    ("Richmond, Québec", [(None, ["CA"], ["Richmond, Québec"])]),
    # A city in a country screening does not know places nothing.
    ("Pristina", [(None, None, ["Pristina"])]),
    # A code that is both a state and a country, as `PE` is, is the one that has the city.
    ("Lima, PE", [(None, ["PE"], ["Lima, PE"])]),
    # A state that names one country decides before the city table, which lists only the UK's Liverpool.
    ("Remote - Liverpool, NY", [("remote", ["US"], ["Liverpool, NY"])]),
    ("Recife, PE", [(None, ["BR"], ["Recife, PE"])]),
    ("Brooklin, SP, Brazil", [(None, ["BR"], ["Brooklin, SP, Brazil"])]),
    # Every country a list names counts, and accents do not hide a country's name.
    ("United States, Brazil", [(None, ["US", "BR"], [])]),
    ("México", [(None, ["MX"], [])]),
    ("San Francisco, CA • New York, NY • United States", [(None, ["US"], ["San Francisco, CA", "New York, NY"])]),
    # A part may name several modes.
    ("Remote/Hybrid", [("remote", None, []), ("hybrid", None, [])]),
    # A region beside a city is a worksite, not a hiring area: the site is where the city is.
    ("LATAM, São Paulo", [(None, ["BR"], ["LATAM, São Paulo"])]),
    # An option listed only at places in known countries hires there, whatever its mode.
    ("Pune, India", [(None, ["IN"], ["Pune, India"])]),
    # A spaced dash separates a place's pieces as a comma does, in either order.
    ("India - Bengaluru; India - Pune", [(None, ["IN"], ["India - Bengaluru", "India - Pune"])]),
    ("Office - Israel - Tel Aviv", [(None, ["IL"], ["Office - Israel - Tel Aviv"])]),
    # A place may lead with its state or country, join its pieces with bare hyphens, or put qualifiers after a space.
    ("Georgia - Atlanta", [(None, ["US"], ["Georgia - Atlanta"])]),
    ("PA - Pittsburgh", [(None, ["US"], ["PA - Pittsburgh"])]),
    ("BRA - Bela Cintra - Sao Paulo", [(None, ["BR"], ["BRA - Bela Cintra - Sao Paulo"])]),
    ("United States-Missouri-Kansas City", [(None, ["US"], ["United States-Missouri-Kansas City"])]),
    ("Dallas TX USA", [(None, ["US"], ["Dallas TX USA"])]),
    ("Stavanger (Norway)", [(None, ["NO"], ["Stavanger (Norway)"])]),
    # A hyphenated city stays whole.
    ("Vitoria-Gasteiz, Spain", [(None, ["ES"], ["Vitoria-Gasteiz, Spain"])]),
    # It narrows a place and never lists one: a region before a country is that country.
    ("LATAM - Argentina", [(None, ["AR"], ["LATAM - Argentina"])]),
    ("United States | São Paulo, Brazil", [(None, ["US", "BR"], ["São Paulo, Brazil"])]),
    # Three or more countries are a list of them, and a trailing Only restates the place.
    ("Germany, France, Spain", [(None, ["DE", "FR", "ES"], [])]),
    # Codes are no such list: `LA, CA` is Los Angeles, California.
    ("Remote - LA, CA, US", [("remote", ["US"], ["LA, CA, US"])]),
    # A place listed beside a worksite does not place it: `CA` here is California, so the site is in the US.
    ("Canada | San Francisco, CA", [(None, ["CA", "US"], ["San Francisco, CA"])]),
    ("Remote - United States Only", [("remote", ["US"], [])]),
    ("Remoto - Mexico", [("remote", ["MX"], [])]),
    # A label no piece reads is placed by the names among its words: a country's code at either end, a state's name,
    # a city's other spelling, or a large city's name.
    ("PHL-Taguig City-CitiPlaza", [(None, ["PH"], ["PHL-Taguig City-CitiPlaza"])]),
    ("NSW - SHS 2 Holt Street Surry Hills", [(None, ["AU"], ["NSW - SHS 2 Holt Street Surry Hills"])]),
    ("München", [(None, ["DE"], ["München"])]),
    ("Midtown Manhattan, New York City", [(None, ["US"], ["Midtown Manhattan, New York City"])]),
    # A lone city's name beside another name may be a street's: São Paulo's `Faria Lima` is not in Lima, Peru.
    ("Faria Lima", [(None, None, ["Faria Lima"])]),
    ("Curitiba Hub", [(None, ["BR"], ["Curitiba Hub"])]),
    # Another country's code beside a city disputes it; a state code of the city's own country does not.
    ("US_Paris_Office", [(None, None, ["US_Paris_Office"])]),
    ("US_Sao_Paulo_Office", [(None, None, ["US_Sao_Paulo_Office"])]),
    ("BRA_Sao_Paulo_Office", [(None, ["BR"], ["BRA_Sao_Paulo_Office"])]),
    # Names in different countries place nothing.
    ("Paris Lisboa Hub", [(None, None, ["Paris Lisboa Hub"])]),
    ("World Wide - Remote", [("remote", "anywhere", [])]),
    # Words a label uses for working from home are remote.
    ("Homeworker - UK", [("remote", ["GB"], [])]),
    ("Boston (Onsite) Preferred, New York (Onsite), or Remote",
     [("remote", None, ["Boston (Onsite) Preferred, New York (Onsite), or"])]),
    ("USA - Virtual - Kansas | BRA - Virtual - Brazil", [("remote", ["US", "BR"], [])]),
    # A conflicting country in the label prevents an exclusive US hiring area.
    ("USA - Remote | Brazil", [("remote", ["US"], []), (None, ["BR"], [])]),
    ("USA - Remote, Brazil", [(None, None, ["USA - Remote, Brazil"])]),
    ("USA - Remote - Brazil", [(None, None, ["USA - Remote - Brazil"])]),
    ("USA - Remote - Brazil (São Paulo)", [(None, None, ["USA - Remote - Brazil (São Paulo)"])]),
])
def test_a_location_label_with_a_mode_states_the_option_it_describes(label, options):
    facts = board_facts("greenhouse", {"location": {"name": label}}, {})
    assert summary(facts)["work_options"] == options
    assert {(item.ref, item.quote) for item in facts.work_options.claims} == {("location.name", label)}


@pytest.mark.parametrize("label", ["N/A", "TBD", "Not disclosed", "UNAVAILABLE", "G&A", "Clinical Development",
                                   "Quality", "UNAVAILABLE, UNAVAILABLE, UNAVAILABLE", "Multiple Locations"])
def test_a_placeholder_label_names_no_place(label):
    assert board_facts("greenhouse", {"location": {"name": label}}, {}).work_options.state == "unstated"
    assert board_facts("web", {"place_labels": [label]}, {}).work_options.state == "unstated"


def test_a_long_label_from_a_board_is_read_without_backtracking():
    label = "Berlin" + " -" * 50_000 + " x"
    [option] = board_facts("greenhouse", {"location": {"name": label}}, {}).work_options.claims
    assert option.value.worksites == [label]


def test_a_remote_board_field_with_a_place_listed_as_remote_keeps_the_other_countries_out_of_the_hiring_area():
    raw = {"workplaceType": "remote", "categories": {"location": "Remote", "allLocations": ["Remote", "Canada"]}}
    assert summary(board_facts("lever", raw, {}))["work_options"] == [("remote", None, []), (None, ["CA"], [])]


def test_locations_listed_in_separate_fields_are_one_option_per_mode():
    raw = {"locations": [{"name": "Remote (United States)", "workplaceType": "REMOTE"},
                         {"name": "Remote (Canada)", "workplaceType": "REMOTE"}]}
    [option] = board_facts("rippling", raw, {}).work_options.claims
    assert (option.value.mode, option.value.hiring_area, option.ref) == (
        "remote", ["US", "CA"], "locations[0].workplaceType, locations[0].name, locations[1].workplaceType, "
                                "locations[1].name")


@pytest.mark.parametrize("interval, period", [("1 MONTH", "monthly"), ("2 WEEK", None), ("0.5 MONTH", None)])
def test_a_pay_interval_that_is_a_multiple_of_a_period_states_no_period(interval, period):
    raw = {"compensation": {"compensationTiers": [ashby_tier(1, 2, interval=interval)]}}
    assert summary(board_facts("ashby", raw, {}))["pay"] == [(Decimal(1), Decimal(2), "USD", period, None)]


@pytest.mark.parametrize("label, types", [
    ("Full Time / Contractor", ["full-time", "contract"]),
    ("Part Time, Temporary", ["part-time", "temporary"]),
    ("Full-time and Intern", ["full-time", "internship"]),
    ("Full-time/Contract", ["full-time", "contract"]),
    # A label no type names states nothing.
    ("Regular", []),
    ("Non-US Contractor", []),
])
def test_an_explicit_list_of_employment_types_is_split_before_each_label_is_read_whole(label, types):
    facts = board_facts("greenhouse", {"metadata": [{"name": "Employment Type", "value": label}]}, {})
    assert [claim.value for claim in facts.employment_types.claims] == types
    assert facts.employment_types.state == ("stated" if types else "unstated")


@pytest.mark.parametrize("label", ["Full Time / Freelancer-ish", "Full Time, Seasonal"])
def test_a_list_with_a_label_no_type_names_could_hold_another_option_so_the_fact_fails(label):
    facts = board_facts("greenhouse", {"metadata": [{"name": "Employment Type", "value": label}]}, {})
    assert (facts.employment_types.claims, facts.employment_types.unread_cause) == ([], "read_failed")


TUCSON = {"jobLocationType": "TELECOMMUTE",
          "jobLocation": {"address": {"addressLocality": "Tucson", "addressRegion": "AZ", "addressCountry": "US"}}}


@pytest.mark.parametrize("job, options", [
    # Google defines TELECOMMUTE with a worksite country and no applicant requirement as remote in that country.
    (TUCSON, [("remote", ["US"], []), (None, ["US"], ["Tucson, AZ, US"])]),
    ({**TUCSON, "applicantLocationRequirements": {"@type": "Country", "name": "Canada"}},
     [("remote", ["CA"], []), (None, ["US"], ["Tucson, AZ, US"])]),
    # An applicant requirement that names no country takes precedence and states no hiring area.
    ({**TUCSON, "applicantLocationRequirements": {"@type": "AdministrativeArea", "name": "Latin America"}},
     [("remote", None, []), (None, ["US"], ["Tucson, AZ, US"])]),
    # A requirement that identifies its place only by @id, here Wikidata's Canada, is explicit and states no hiring
    # area, whether it stands alone or beside a named country. The US office never stands in for it.
    ({**TUCSON, "applicantLocationRequirements": {"@type": "Country", "@id": "https://www.wikidata.org/wiki/Q16"}},
     [("remote", None, []), (None, ["US"], ["Tucson, AZ, US"])]),
    ({**TUCSON, "applicantLocationRequirements": [{"@type": "Country", "name": "Brazil"},
                                                  {"@type": "Country", "@id": "https://www.wikidata.org/wiki/Q16"}]},
     [("remote", None, []), (None, ["US"], ["Tucson, AZ, US"])]),
    # An entry that names no place and has no @id is explicit and unresolved too, and it is not cited.
    ({**TUCSON, "applicantLocationRequirements": {"@type": "Country"}},
     [("remote", None, []), (None, ["US"], ["Tucson, AZ, US"])]),
    # With no work mode to cite, the entry leaves nothing to cite, so only the work options fail to read.
    ({"applicantLocationRequirements": {"@type": "Country"}}, "read_failed"),
    ({"applicantLocationRequirements": [{"@type": "Country", "name": "  "}], "employmentType": "FULL_TIME"},
     "read_failed"),
    # A worksite with no country states no hiring area, and so does a remote posting with no worksite country.
    ({**TUCSON, "jobLocation": [TUCSON["jobLocation"], {"address": "Moon Base"}]},
     [("remote", None, ["Tucson, AZ, US", "Moon Base"])]),
])
def test_remote_job_posting_markup_falls_back_to_the_worksite_country_as_its_hiring_area(job, options):
    assert summary(board_facts("jsonld", schema_job(**job), {}))["work_options"] == options


def test_the_claim_builder_refuses_a_claim_with_no_citation():
    from rolewatch.boards.facts import Malformed, claim
    assert claim("x", [("a", "b"), ("", "q"), ("r", " "), (None, "q"), ("r", None)])["ref"] == "a"
    for cites in ([], [("", "")], [("ref", "  ")], [(" ", "quote")], [("ref", None)], [(None, None)]):
        with pytest.raises(Malformed):
            claim("x", cites)


JUNK = ["", "  ", None, {}, [], [{}], {"name": ""}, {"@type": "Country"}, [{"@type": "Country"}], 0, False]


@pytest.mark.parametrize("kind", FULL)
def test_junk_in_any_published_field_never_aborts_the_read_or_yields_an_uncited_claim(kind):
    def leaves(node, path=()):
        yield path
        if isinstance(node, dict):
            for key, child in node.items():
                yield from leaves(child, (*path, key))
        elif isinstance(node, list):
            for index, child in enumerate(node):
                yield from leaves(child, (*path, index))

    def replaced(node, path, junk):
        if not path:
            return junk
        copy = dict(node) if isinstance(node, dict) else list(node)
        copy[path[0]] = replaced(node[path[0]], path[1:], junk)
        return copy

    raw = FULL[kind][0]
    for path in leaves(raw):
        for junk in JUNK:
            facts = board_facts(kind, replaced(raw, path, junk), POSTING)
            for _, fact in facts:
                for item in fact.claims:
                    assert item.ref.strip() and item.quote.strip()


def test_an_applicant_requirement_known_only_by_id_is_cited_by_it():
    job = schema_job(**{**TUCSON, "applicantLocationRequirements": {"@id": "https://www.wikidata.org/wiki/Q16"}})
    claim = board_facts("jsonld", job, {}).work_options.claims[0]
    assert "jobPosting.applicantLocationRequirements.@id" in claim.ref
    assert "https://www.wikidata.org/wiki/Q16" in claim.quote


@pytest.mark.parametrize("kind, raw, field", [
    ("lever", {"workplaceType": "remote", "country": "{}", "categories": {"location": "London"}}, "country"),
    ("workable", {"workplaceType": "remote", "locations": [{"city": "London", "countryCode": "{}"}]},
     "locations[0].countryCode"),
    ("breezy", {"locations": [{"name": "London", "country": {"id": "{}"}}]}, "locations[0].country.id"),
    ("ashby", {"workplaceType": "Remote", "location": "London", "address": {"postalAddress": {"addressCountry": "{}"}}},
     "address.postalAddress.addressCountry"),
    ("workday", {"jobPostingInfo": {"location": "London", "country": {"alpha2Code": "{}"}}},
     "jobPostingInfo.country.alpha2Code"),
    ("oracle", {"requisition": {"PrimaryLocation": "London", "PrimaryLocationCountry": "{}"}},
     "requisition.PrimaryLocationCountry"),
])
def test_a_board_country_that_shapes_the_location_is_cited_so_changing_it_changes_the_evidence(kind, raw, field):
    def claim(country):
        filled = json.loads(json.dumps(raw).replace("{}", country))
        return board_facts(kind, filled, {}).work_options.claims[0]
    uk, canada = claim("GB"), claim("CA")
    assert field in uk.ref.split(", ") and uk.quote != canada.quote and uk.value != canada.value


@pytest.mark.parametrize("kind, raw", [
    ("lever", {"workplaceType": {"value": "remote"}}),
    ("ashby", {"workplaceType": ["Remote"]}),
    ("workable", {"workplaceType": 1}),
    ("greenhouse", {"metadata": [{"name": "Workplace Type", "value": {"label": "Remote"}}]}),
    ("greenhouse", {"metadata": ["Workplace Type"]}),
    ("workday", {"jobPostingInfo": {"remoteType": {"label": "Remote"}}}),
    ("smartrecruiters", {"customField": [{"fieldLabel": "Role Type", "valueLabel": {"label": "Home"}}]}),
    ("pinpoint", {"workplace_type": True}),
    ("rippling", {"locations": [{"name": "Remote (United States)", "workplaceType": {"id": "REMOTE"}}]}),
    ("oracle", {"requisition": {"WorkplaceType": ["On-site"]}}),
    ("bamboohr", {"locationType": {"id": 2}}),
    ("recruitee", {"locations": ["Utrecht"]}),
    ("personio", {"additionalOffices": [{"name": "Munich"}]}),
    ("codelitt", {"place_labels": [{"name": "Remote"}]}),
])
def test_a_workplace_or_location_field_of_the_wrong_shape_fails_the_work_options(kind, raw):
    facts = board_facts(kind, raw, {})
    assert (facts.work_options.claims, facts.work_options.unread_cause) == ([], "read_failed")


@pytest.mark.parametrize("kind, raw", [("lever", {"workplaceType": None}), ("lever", {"workplaceType": ""}),
                                       ("lever", {}), ("pinpoint", {"workplace_type": None})])
def test_an_absent_workplace_field_states_nothing(kind, raw):
    assert board_facts(kind, raw, {}).work_options.state == "unstated"


@pytest.mark.parametrize("kind, raw, fact", [
    ("lever", {"categories": {"commitment": {"id": "ft"}}}, "employment_types"),
    ("rippling", {"payRangeDetails": [{"rangeStart": {"value": 1}, "currency": "USD"}]}, "pay"),
    ("rippling", {"payRangeDetails": [{"rangeStart": 1, "currency": ["USD"]}]}, "pay"),
    ("rippling", {"payRangeDetails": ["USD 1"]}, "pay"),
    ("greenhouse", {"pay_input_ranges": [{"min_cents": "a lot", "currency_type": "USD"}]}, "pay"),
])
def test_a_field_of_the_wrong_shape_fails_the_fact_it_feeds(kind, raw, fact):
    facts = board_facts(kind, raw, {})
    assert (getattr(facts, fact).claims, getattr(facts, fact).unread_cause) == ([], "read_failed")


@pytest.mark.parametrize("case", ATS_FEEDS, ids=lambda case: case["kind"])
def test_every_board_claim_on_a_saved_feed_quotes_the_fields_it_cites(monkeypatch, case):
    postings = saved_feed(monkeypatch, case)
    for posting in postings:
        facts = board_facts(case["kind"], posting["raw"], posting)
        for name, fact in facts:
            for item in fact.claims:
                if item.ref == "company":
                    continue
                assert quotes_cited_fields(item.model_dump(), lambda ref: text_at(posting["raw"], ref)), (name, item)  # noqa: B023


def test_a_salary_claim_cites_the_amount_currency_period_and_market_fields(monkeypatch):
    case = next(case for case in ATS_FEEDS if case["kind"] == "rippling")
    posting = next(posting for posting in saved_feed(monkeypatch, case) if posting["raw"].get("payRangeDetails"))
    [claim] = board_facts("rippling", posting["raw"], posting).pay.claims
    assert claim.value.market == ["US"] and (claim.value.minimum, claim.value.maximum) == (165000, 185000)
    assert claim.ref == ("payRangeDetails[0].rangeStart, payRangeDetails[0].rangeEnd, payRangeDetails[0].currency, "
                         "payRangeDetails[0].frequency, payRangeDetails[0].location")
    assert claim.quote == "165000.0\n185000.0\nUSD\nYEAR\nRemote (United States)"


@pytest.mark.parametrize("job, pay", [
    ({"baseSalary": {"currency": "USD", "value": {"minValue": 90000, "maxValue": 120000, "unitText": "MONTH"}}},
     (Decimal(90000), Decimal(120000), "USD", "monthly", None)),
    # An exact figure is both ends of the range, as a bare number or as a value with no bounds.
    ({"baseSalary": {"currency": "EUR", "value": 5000}}, (Decimal(5000), Decimal(5000), "EUR", None, None)),
    ({"baseSalary": {"currency": "USD", "value": {"value": 40, "minValue": 0, "unitText": "HOUR"}}},
     (Decimal(40), Decimal(40), "USD", "hourly", None)),
])
def test_job_posting_salary_reads_a_range_or_an_exact_figure(job, pay):
    assert summary(board_facts("teamtailor", schema_job(**job), {}))["pay"] == [pay]


def test_job_posting_employment_type_may_be_one_label():
    assert summary(board_facts("teamtailor", schema_job(employmentType="PART_TIME"), {}))["employment_types"] == [
        "part-time"]


@pytest.mark.parametrize("kind, raw", [
    ("ashby", {"compensation": {"compensationTiers": [ashby_tier(100, 120, title="United States"),
                                                      ashby_tier(150, 180, title="San Francisco Bay Area")]}}),
    ("rippling", {"payRangeDetails": [{"rangeStart": 100, "currency": "USD", "location": "Remote (United States)"},
                                      {"rangeStart": 150, "currency": "USD", "location": "Bay Area"}]}),
])
def test_a_pay_range_for_a_market_that_is_not_a_country_leaves_the_posting_pay_to_the_description(kind, raw):
    assert board_facts(kind, raw, {}).pay.state == "unstated"


@pytest.mark.parametrize("raw, options", [
    # A worksite in another country than the one listed is hirable too.
    ({"workplaceType": "remote", "country": "GB",
      "categories": {"location": "London", "allLocations": ["London", "United States"]}},
     [("remote", ["US", "GB"], ["London, GB"])]),
    # A label that is the board's own country code is the country.
    ({"workplaceType": "remote", "country": "DE", "categories": {"location": "DE"}}, [("remote", ["DE"], [])]),
    # A label that names another country than the board's is a worksite, such as Georgia in the United States.
    # A remote option listed only there hires in the worksite's country.
    ({"workplaceType": "remote", "country": "US", "categories": {"location": "Georgia"}},
     [("remote", ["US"], ["Georgia, US"])]),
    ({"workplaceType": "remote", "categories": {"allLocations": ["Poland", "Brazil", "Georgia"]}},
     [("remote", ["PL", "BR"], ["Georgia"])]),
    # A remote option at a place in no known country states no hiring area.
    ({"workplaceType": "remote", "categories": {"location": "Moon Base"}}, [("remote", None, ["Moon Base"])]),
])
def test_a_location_names_the_countries_it_is_hirable_in_only_as_the_board_states_them(raw, options):
    assert summary(board_facts("lever", raw, {}))["work_options"] == options


@pytest.mark.parametrize("kind, raw, options", [
    # Workday postings saved before the adapter kept the payload hold only their labels and workplace.
    ("workday", {"place_labels": ["Singapore"], "workplaceType": "Hybrid"}, [("hybrid", ["SG"], [])]),
    # So do schema.org postings. Teamtailor's saved applicant requirements, listed first, state no hiring area.
    ("teamtailor", {"place_labels": ["United States", "Wasquehal, FR"], "screening_locations": ["United States"],
                    "workplaceType": None}, [(None, ["FR"], ["Wasquehal, FR"])]),
    # A SmartRecruiters location that is neither hybrid nor remote is on-site.
    ("smartrecruiters", {"location": {"city": "Pune", "country": "in", "remote": False, "hybrid": False}},
     [("onsite", ["IN"], ["Pune, in"])]),
])
def test_a_board_that_states_where_and_how_through_saved_fields_keeps_both(kind, raw, options):
    assert summary(board_facts(kind, raw, {}))["work_options"] == options


@pytest.mark.parametrize("kind, raw, countries", [
    ("greenhouse", {"location": {"name": "Pune, India"}}, ["IN"]),
    # The board's country field places the site it comes with.
    ("forem", {"lieuxtravaillocalite": ["Namur"], "lieuxtravailregionnuts": ["BE"]}, ["BE"]),
    ("greenhouse", {"location": {"name": "Canada | San Francisco, CA"}}, ["US"]),
    ("greenhouse", {"location": {"name": "Canada | Moon Base"}}, None),
])
def test_a_worksite_is_placed_only_by_its_own_label_or_country_field(kind, raw, countries):
    [option] = board_facts(kind, raw, {}).work_options.claims
    assert option.value.worksite_countries == countries


@pytest.mark.parametrize("alternative, area", [
    ("Remote - Greater São Paulo", None), ("Remote - São Paulo, Brazil", ["US", "BR"]),
])
def test_a_remote_alternative_can_extend_or_leave_open_the_hiring_area(alternative, area):
    raw = {"jobPostingInfo": {"location": "USA - Virtual - Kansas", "additionalLocations": [alternative]}}
    [claim] = board_facts("workday", raw, POSTING).work_options.claims
    assert claim.value.hiring_area == area


def test_offices_only_supply_missing_locations():
    raw = {"offices": [{"location": "Boston, MA"}], "location": {"name": "Multiple Locations"}}
    assert board_inputs("greenhouse", raw) == raw
    remote = {"location": {"name": "Remote"}}
    assert board_inputs("greenhouse", raw | remote) == remote


# The board-facts reader and everything it reads, and their digest when BOARD_FACTS_REVISION was last decided.
READER_FILES = ("boards/facts.py", "boards/common.py", "posting_facts.py", "text.py", "countries.py", "countries.json",
                "city_countries.json")
READER_DIGEST = "ad9ff46faf98e32a004fe5f355083896085aa75e58bcd791294034ac8ed46a4b"


def test_reader_edits_decide_the_board_facts_revision():
    root = Path(index_version.__file__).parent
    digest = sha256(b"".join(sha256((root / path).read_bytes()).digest() for path in READER_FILES)).hexdigest()
    assert digest == READER_DIGEST, (
        f"The board-facts reader changed. If its output changed, set index_version.BOARD_FACTS_REVISION to a new "
        f"value (the worker then rewrites the board facts of every version). Either way, set READER_DIGEST to "
        f"{digest}.")


class Recorded(dict):
    """A payload that records each field path a reader looks up, present or not; `*` marks a whole object read."""
    def __init__(self, value, path=(), reads=None):
        super().__init__(value)
        self.path, self.reads = path, set() if reads is None else reads

    def _at(self, key, value):
        path = (*self.path, key)
        if isinstance(value, dict):
            return Recorded(value, path, self.reads)
        self.reads.add(path)
        # A list's objects share its path, as the stored projection reads them.
        return [Recorded(item, path, self.reads) if isinstance(item, dict) else item for item in value] \
            if isinstance(value, list) else value

    def __getitem__(self, key):
        return self._at(key, super().__getitem__(key))

    def get(self, key, default=None):
        return self._at(key, super().__getitem__(key)) if key in self else self._at(key, default)

    def __contains__(self, key):
        self.reads.add((*self.path, key))
        return super().__contains__(key)

    def __iter__(self):
        self.reads.add((*self.path, "*"))
        return super().__iter__()

    def items(self):
        self.reads.add((*self.path, "*"))
        return super().items()


def stored(shape, path):
    """Whether the stored projection keeps what a lookup at `path` reads."""
    for key in path:
        if shape is None:
            return True
        if key == "*" or key not in shape:
            return False
        shape = shape[key]
    return True


@pytest.mark.parametrize("kind", FULL)
def test_the_index_stores_every_payload_field_its_readers_use(monkeypatch, kind):
    payloads = [FULL[kind][0], *(posting["raw"] for case in ATS_FEEDS if case["kind"] == kind
                                 for posting in saved_feed(monkeypatch, case))]
    for payload in payloads:
        raw = Recorded(payload)
        posting = {"title": "Data Engineer - Remote", "company": "Acme", "url": "https://example.com/job", "raw": raw}
        index_version.read_board_facts(kind, posting)
        posting_location(kind, raw)
        posting_employment(raw)
        stated_name(raw)
        index_store._published_at(raw)
        if kind in ADAPTERS:
            ADAPTERS[kind].expired(raw)
        assert not {path for path in raw.reads if not stored(stored_shape(kind), path)}

import json
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from pydantic import create_model

from rolewatch import description_facts, paid_usage
from rolewatch.paid_usage import response_text
from rolewatch.posting_facts import PASSAGE_MARK
from rolewatch.evals import __main__ as cli
from rolewatch.evals import recordings
from rolewatch.evals.posting_facts_sample import SAMPLE_VERSION
from rolewatch.evals.targets import description_facts as target
from rolewatch.evals.recordings import Recorder

POSTING = {
    "title": "Senior Data Engineer",
    "description": "You own our batch pipelines and the warehouse.\n"
                   "Fully remote within Brazil or Mexico.\n"
                   "Candidates must already be authorized to work in the United States.\n"
                   "Pay: USD 90,000 - 120,000 per year.\n"
                   "Compensation: $5,000 - $7,000 per month.\n"
                   "For hires in LATAM the range is USD 60,000 - 80,000 per year.\n"
                   "For hires in DACH the range is USD 60,000 - 80,000 per year.\n"
                   "Contract rate: USD 10,000 - 20,000.\n"
                   "For US-based hires the range is USD 60,000 - 80,000 per year.\n"
                   "Hires in Brazil earn USD 60,000 - 80,000 per year.\n"
                   "Join us: USD 60,000 - 80,000 per year.\n"
                   "Salário: R$ 10.000 - R$ 15.000 por mês.\n"
                   "We may sponsor visas for strong candidates.\n"
                   "We are unable to sponsor visas.\n"
                   "You must work from our office every Wednesday.",
}


CombinedFixtureReading = create_model("CombinedFixtureReading", **{name: (group.output, ...) for name, group in description_facts.GROUPS.items()})


def empty_reading(**groups):
    reading = {"work_options": [], "application_requirements": [],
               "employment": {"employment_types": [], "local_payroll_only": None}, "pay": [],
               "employer_hq_country": None, "required_languages": [], "role_level": None,
               "duties_and_skills": {"statements": []},
               "primary_work": []}
    return CombinedFixtureReading.model_validate(reading | groups)


def option(mode, quote, hiring_area=None, **fields):
    return {"mode": mode, "area_quote": None, "hiring_area": hiring_area, "worksites": [],
            "attendance": None, "zone_words": None, "quote": quote} | fields


def requirement(kind, country, quote, cadence=None):
    cadence = cadence or ("regular" if kind == "onsite_attendance" else None)
    return {"kind": kind, "country": country, "cadence": cadence, "quote": quote}


def pay(quote, *, minimum, maximum, currency, market=None):
    return {"minimum": minimum, "maximum": maximum, "currency": currency, "market": market, "quote": quote}


@pytest.mark.parametrize("step,groups", [(description_facts.LOCATION_STEP, ("work_options",)),
                                        (description_facts.STEP, description_facts.DETAIL_GROUPS)])
def test_the_request_holds_the_posting_and_nothing_about_the_user(monkeypatch, step, groups):
    def reply(model, prompt, payload, *, step):
        assert tuple(model.schema.model_fields) == groups
        assert payload.keys() == {"title", "description"}
        return model.schema.model_validate(empty_reading().model_dump())

    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    def responses(body, *, step):
        assert step == description_facts.LOCATION_STEP
        assert body["input"][0]["role"] == "developer"
        assert json.loads(body["input"][1]["content"]) == {
            "title": POSTING["title"], "description": POSTING["description"],
        }
        assert body["max_output_tokens"] == 1280
        assert body["reasoning"] == {"effort": "low"}
        assert body["prompt_cache_options"] == {"mode": "explicit"}
        assert body["input"][0]["content"][0]["prompt_cache_breakpoint"] == {"mode": "explicit"}
        return {"work_options": []}

    if step == description_facts.LOCATION_STEP:
        monkeypatch.setattr(description_facts, "invoke_openai_responses", responses)
        monkeypatch.setattr(description_facts, "invoke_openai", lambda *_, **__: pytest.fail("Called Chat Completions"))
    else:
        monkeypatch.setattr(description_facts, "invoke_openai", reply)
    facts, reading = description_facts.extract(POSTING, step)
    assert description_facts.saved_reading(step, reading, POSTING["description"])
    assert {getattr(facts, name).state for name in type(facts).model_fields} == {"unstated"}


def test_a_failed_reply_raises_so_the_caller_can_retry(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    monkeypatch.setattr(description_facts, "invoke_openai", lambda *args, **kwargs: None)
    with pytest.raises(ValueError):
        description_facts.extract(POSTING, description_facts.STEP)


@pytest.mark.parametrize("status,part", [
    ("incomplete", {"type": "output_text", "text": '{"work_options": []}'}),
    ("completed", {"type": "refusal", "refusal": "Unable to read this posting."}),
])
def test_unusable_location_responses_do_not_supply_facts(status, part):
    assert not response_text({"status": status, "output": [{"type": "message", "content": [part]}]})


@pytest.mark.parametrize("failed", [False, True], ids=["reported_usage", "missing_usage"])
def test_sync_location_reserves_the_count_and_records_each_attempt(monkeypatch, failed):
    body = description_facts.location_request(POSTING)
    client = MagicMock()
    client.__enter__.return_value = client
    client.with_options.return_value = client
    client.responses.input_tokens.count.return_value = SimpleNamespace(input_tokens=100)
    create = client.responses.create
    create.return_value.model_dump.return_value = {
        "status": "completed", "model": "gpt-6-luna",
        "usage": {"input_tokens": 100, "output_tokens": 200,
                  "input_tokens_details": {"cached_tokens": 20, "cache_write_tokens": 30}},
        "output": [{"type": "message", "content": [{"type": "output_text", "text": '{"work_options": []}'}]}],
    }
    hold = object()
    reserve = Mock(return_value=hold)
    record = Mock()
    monkeypatch.setattr(paid_usage, "OpenAI", lambda **_: client)
    monkeypatch.setattr(paid_usage, "reserve_call", reserve)
    monkeypatch.setattr(paid_usage, "record_usage", record)

    if failed:
        create.side_effect = ValueError("No usage returned")
        with pytest.raises(ValueError, match="No usage returned"):
            paid_usage.invoke_openai_responses(body, step=description_facts.LOCATION_STEP)
        record.assert_called_once_with(hold, input_tokens=0, output_tokens=0, estimated_dollars=None)
    else:
        assert paid_usage.invoke_openai_responses(body, step=description_facts.LOCATION_STEP) == {"work_options": []}
        record.assert_called_once_with(hold, input_tokens=100, output_tokens=200,
                                       estimated_dollars=Decimal("0.00010895"))
    reserve.assert_called_once_with("openai", Decimal("0.0006525"))
    client.with_options.assert_called_once_with(max_retries=3)
    create.assert_called_once_with(**body, service_tier="default")


def test_claims_keep_only_quotes_from_the_description_and_normalize_countries():
    reading = empty_reading(
        work_options=[option("remote", "fully remote within  brazil or mexico.", hiring_area=["Brazil", "Mexico"]),
                      option("onsite", "Work from our\x00 Austin office.", hiring_area=None, worksites=["Austin"])],
        application_requirements=[requirement("work_authorization", "the United States",
                                              "authorized to work in the United States")],
        primary_work=[{"quote": "You own our batch pipelines and the warehouse."}],
    )

    facts, dropped = description_facts.ground(reading, POSTING["description"])

    # The onsite option's quote is not in the description, so it is kept only as uncertain, without the NUL that
    # PostgreSQL cannot store.
    remote, onsite = facts.work_options.claims
    assert (onsite.value.mode, onsite.value.uncertain, onsite.value.worksites) == ("onsite", True, [])
    assert onsite.quote == "Work from our Austin office."
    assert remote.value.hiring_area == ["BR", "MX"]
    assert remote.quote == "Fully remote within Brazil or Mexico."
    assert (remote.source, remote.ref) == ("description", "description")
    assert facts.application_requirements.claims[0].value.country == "US"
    assert facts.primary_work.claims[0].value.text == "You own our batch pipelines and the warehouse."
    assert dropped == {"work_options": 1}


def test_a_work_option_with_a_place_code_cannot_map_leaves_the_area_unstated():
    description = "Fully remote within Brazil or Patagonia."
    reading = empty_reading(work_options=[option("remote", description, hiring_area=["Brazil", "Patagonia"])])
    facts, _ = description_facts.ground(reading, description)
    assert facts.work_options.claims[0].value.hiring_area is None


@pytest.mark.parametrize("places, area", [
    (["FL", "GA", "IL", "NY", "NC", "PA", "TN", "TX"], ["US"]),
    (["Florida residents", "Georgia"], ["US"]),
    (["United States of America"], ["US"]),
    (["Ontario", "BC"], ["CA"]),
    # A code or name that is also a country's says which only beside a sure state.
    (["GA"], None),
    (["US", "CA"], None),
    # A place inside a country, or a region named by its adjective, reads as that country or region.
    (["anywhere in the US"], ["US"]),
    (["within Germany"], ["DE"]),
    (["Poland", "another Eastern European country"],
     list(dict.fromkeys(["PL", *description_facts.country_data.REGIONS["eastern europe"]]))),
    # A place no reader maps still leaves the whole area unknown.
    (["Poland", "any other country"], None),
])
def test_a_hiring_area_of_states_or_provinces_is_their_country(places, area):
    assert description_facts.countries(places, parts=True) == area


@pytest.mark.parametrize("zone_words, expected", [
    ("US Time Zones (EST–PST)", (-8, -5)),
    ("Central or Eastern time zones", (-6, -5)),
    ("Central, Mountain or Pacific time zones", (-8, -6)),
    ("ET", (-5, -5)),
    ("PT to ET", (-8, -5)),
    ("ET/CT", (-6, -5)),
    ("EST/PST", (-8, -5)),
    ("Eastern Time Zone", (-5, -5)),
    ("Eastern timezone", (-5, -5)),
    ("Pacific Standard Time", (-8, -8)),
    ("Central European Time", (1, 1)),
    ("Eastern European timezones", (2, 2)),
    ("UTC-6 and UTC-3", (-6, -3)),
    ("CET", (1, 1)),
    ("UTC-9", None),
    ("Brasil", None),
    ("UTC-16", None),
])
def test_a_time_zone_range_uses_supported_zone_words_from_its_quote(zone_words, expected):
    quoted_words = "Central or Eastern time zones" if zone_words == "UTC-9" else zone_words
    description = f"Fully remote within Brasil and working in {quoted_words}."
    reading = empty_reading(work_options=[option("remote", description, hiring_area=["Brasil"], zone_words=zone_words)])
    facts, _ = description_facts.ground(reading, description)
    assert facts.work_options.claims[0].value.located_utc_range == expected
    assert facts.work_options.claims[0].value.hiring_area == ["BR"]


WORKDAY = ("Fully remote within Brazil.\n"
           "Remote with core hours 9-5 EST.\n"
           "Remote anywhere in the United States.\n"
           "Trabalho em home office.\n"
           "We are open to hiring a Remote Employee.\n"
           "This role is fully remote in Brazil, with annual pay of USD 100,000.\n"
           "Applicants may work fully remotely from any country, including Brazil.\n"
           "Hybrid work is available only to Canadian residents.\n"
           "We hire remotely throughout the Americas and Latin America.\n"
           "Remote (EU, LATAM, or North America preferred)\n"
           "Salary: USD 100,000 per year. This role is fully remote within Brazil.\n"
           "Compensation\n"
           "Remote (Regardless of Location): $286,200 - $326,700\n"
           "Remote, Canada:\nCAD 200,000 - 240,000\n"
           "Benefits\n"
           "We operate on a hybrid work model.\n"
           "Compensation\n"
           "Work Schedule:\nHybrid working mode, 08:00 - 17:00.\n"
           "Location:\nThis role is fully remote in Canada, with annual pay of CAD 90,000.\n"
           "Where:\nFully remote in Chile. Salary: $100,000 per year.\n"
           "Remote, Mexico:\nFully remote in Mexico. Salary: $90,000 per year.\n"
           "U.S. Remote: $100,000–$120,000\n"
           "Work from anywhere: \nEUR 70,000 - 80,000\n"
           "Location:\nFully remote in Brazil. Salary: $100,000 per year.\n"
           "Fully remote in Peru. $100,000 per year.\n"
           "Remote (U.S. only): $100,000–$120,000\n"
           "Remote (U.S. only):\nUSD 90,000 - 110,000")


def test_part_of_a_region_reads_as_the_region_in_a_hiring_area_only():
    places = ["United States", "Canada", "some countries in South America"]
    assert description_facts.countries(places, parts=True) == [
        "US", "CA", *description_facts.country_data.REGIONS["south america"]]
    # A pay range for part of a region may not cover the candidate's country, so the market stays unknown, even
    # when the market copied from the quote is the region alone.
    assert description_facts.countries(places) is None
    quote = "For hires in some countries in South America the range is USD 60,000 - 80,000 per year."
    for market in (["some countries in South America"], ["South America"]):
        reading = description_facts.PayReading(minimum="60,000", maximum="80,000", currency="USD", market=market,
                                               quote=quote)
        assert description_facts.pay_range(reading, quote).period is None


@pytest.mark.parametrize("claim, expected", [
    # A mode quoted from a pay line is no work option, and neither is one under a compensation heading.
    (option("remote", "Remote (Regardless of Location): $286,200 - $326,700", hiring_area=["anywhere"]), None),
    # A pay label stays one when the quote leaves out its amount.
    (option("remote", "Remote (Regardless of Location):", hiring_area=["anywhere"]), None),
    (option("remote", "Remote, Canada:", hiring_area=["Canada"]), None),
    # Pay stated before the quote on its line is another statement.
    (option("remote", "This role is fully remote within Brazil.", hiring_area=["Brazil"]), ("remote", ["BR"])),
    # A benefits list is no pay heading: the employer's working model stated there is this role's mode. A quote that
    # opens with its own heading sits under it, not under the pay heading above.
    (option("hybrid", "We operate on a hybrid work model."), ("hybrid", None)),
    (option("hybrid", "Work Schedule:\nHybrid working mode, 08:00 - 17:00."), ("hybrid", None)),
    # A heading is a pay tier only when the next line is a pay line, not a sentence that also names pay.
    (option("remote", "Location:\nThis role is fully remote in Canada, with annual pay of CAD 90,000.",
            hiring_area=["Canada"]), "unsure"),
    # A sentence ends before the amount, so the line states the mode, and a label above it is no pay tier unless the
    # next line opens with the amount.
    (option("remote", "Fully remote in Chile.", hiring_area=["Chile"]), ("remote", ["CL"])),
    (option("remote", "Where:\nFully remote in Chile.", hiring_area=["Chile"]), ("remote", ["CL"])),
    (option("remote", "Remote, Mexico:", hiring_area=["Mexico"]), ("remote", ["MX"])),
    (option("remote", "Where:\nFully remote in Chile. Salary: $100,000 per year.", hiring_area=["Chile"]),
     ("remote", ["CL"])),
    (option("remote", "Remote, Mexico:\nFully remote in Mexico. Salary: $90,000 per year.", hiring_area=["Mexico"]),
     ("remote", ["MX"])),
    # A dotted place in the label keeps it a label, whether the quote holds the amount or stops before it.
    (option("remote", "U.S. Remote: $100,000–$120,000", hiring_area=["U.S."]), None),
    (option("remote", "U.S. Remote:", hiring_area=["U.S."]), None),
    (option("remote", "U.S. Remote", hiring_area=["U.S."]), None),
    (option("remote", "Remote (U.S. only): $100,000–$120,000", hiring_area=["U.S."]), None),
    (option("remote", "Remote (U.S. only):", hiring_area=["U.S."]), None),
    (option("remote", "Remote (U.S.", hiring_area=["U.S."]), None),
    (option("remote", "Remote (U.S. only):\nUSD 90,000 - 110,000", hiring_area=["U.S."]), None),
    (option("remote", "Work from anywhere:", hiring_area=["anywhere"]), None),
    # A pay label beside a statement is left out of it, so the result holds wherever the quote ends.
    (option("remote", "Fully remote in Brazil.", hiring_area=["Brazil"]), ("remote", ["BR"])),
    (option("remote", "Fully remote in Peru.", hiring_area=["Peru"]), ("remote", ["PE"])),
    (option("remote", "Fully remote in Peru. $100,000 per year.", hiring_area=["Peru"]), ("remote", ["PE"])),
    (option("remote", "Fully remote in Brazil. Salary: $100,000 per year.", hiring_area=["Brazil"]),
     ("remote", ["BR"])),
    (option("remote", "Location:\nFully remote in Brazil. Salary: $100,000 per year.", hiring_area=["Brazil"]),
     ("remote", ["BR"])),
    (option("remote", "Remote (Regardless of Location): $286,200 - $326,700\nRemote, Canada:", hiring_area=["Canada"]),
     None),
    (option("remote", "U.S. Remote: $100,000–$120,000\nWork from anywhere:", hiring_area=["anywhere"]), None),
    # The mode must be backed by its own wording in the quote: an onsite option quoted from a remote line is invented.
    (option("onsite", "Fully remote within Brazil.", hiring_area=["Brazil"]), None),
    # A place the quote does not hold, or an anywhere word it does not hold, leaves the area unstated.
    (option("remote", "We are open to hiring a Remote Employee.", hiring_area=["Brazil"]), ("remote", None)),
    (option("remote", "We are open to hiring a Remote Employee.", hiring_area=["anywhere"]), ("remote", None)),
    (option("remote", "Fully remote within Brazil.", hiring_area=["Brazil"]), ("remote", ["BR"])),
    # A time zone beside a number is no pay, and a place that holds an anywhere word is the place it names.
    (option("remote", "Remote with core hours 9-5 EST."), ("remote", None)),
    (option("remote", "Remote anywhere in the United States.", hiring_area=["anywhere in the United States"]),
     ("remote", ["US"])),
    (option("remote", "Trabalho em home office."), ("remote", None)),
    # A sentence that states the mode beside a pay amount may be either, so its option is uncertain rather than read
    # or dropped as a pay label.
    (option("remote", "This role is fully remote in Brazil, with annual pay of USD 100,000.", hiring_area=["Brazil"]),
     "unsure"),
    # An anywhere phrase beside a named country is still anywhere, and a demonym names its country.
    (option("remote", "Applicants may work fully remotely from any country, including Brazil.",
            hiring_area=["any country", "Brazil"]), ("remote", "anywhere")),
    (option("hybrid", "Hybrid work is available only to Canadian residents.", hiring_area=["Canadian residents"]),
     ("hybrid", ["CA"])),
    # A region with a leading "the", or a name for a group of regions, maps to its countries.
    (option("remote", "We hire remotely throughout the Americas and Latin America.",
            hiring_area=["the Americas", "Latin America"]),
     ("remote", list(dict.fromkeys(description_facts.country_data.REGIONS["americas"] + description_facts.country_data.REGIONS["latin america"])))),
    # The European Union names its member states.
    (option("remote", "Remote (EU, LATAM, or North America preferred)", hiring_area=["EU", "LATAM"]),
     ("remote", list(dict.fromkeys(description_facts.country_data.EUROPEAN_UNION + description_facts.country_data.REGIONS["latam"])))),
])
def test_a_work_option_needs_its_mode_and_place_in_a_quote_that_is_not_pay(claim, expected):
    facts, dropped = description_facts.ground(empty_reading(work_options=[claim]), WORKDAY)
    assert not dropped
    if expected == "unsure":
        [found] = facts.work_options.claims
        assert (found.value.mode, found.value.hiring_area, found.value.uncertain) == (
            claim["mode"], description_facts.countries(claim["hiring_area"], parts=True), True)
        return
    assert not any(item.value.uncertain for item in facts.work_options.claims)
    if expected is None:
        assert facts.work_options.state == "unstated"
        return
    [found] = facts.work_options.claims
    assert (found.value.mode, found.value.hiring_area) == expected


AUTHORIZED = "Candidates must already be authorized to work in the United States."


@pytest.mark.parametrize("claim, expected", [
    (requirement("work_authorization", "United States", AUTHORIZED), ("work_authorization", "US")),
    # A declined sponsorship needs no place, and needs a word that says no.
    (requirement("sponsorship_declined", None, "We are unable to sponsor visas."), ("sponsorship_declined", None)),
    (requirement("sponsorship_declined", None, "We may sponsor visas for strong candidates."), None),
    # No requirement wording of its kind in the quote.
    (requirement("residency", "United States", AUTHORIZED), None),
    # No place in the quote.
    (requirement("work_authorization", "Canada", AUTHORIZED), None),
    (requirement("work_authorization", None, AUTHORIZED), None),
    # Attendance needs its wording, not a place.
    (requirement("onsite_attendance", None, "You must work from our office every Wednesday."), ("onsite_attendance", None)),
    # Only attendance on a regular schedule is a requirement of the role.
    (requirement("onsite_attendance", None, "You must work from our office every Wednesday.", "occasional"), None),
])
def test_an_application_requirement_needs_its_wording_and_place_in_the_quote(claim, expected):
    facts, _ = description_facts.ground(empty_reading(application_requirements=[claim]), POSTING["description"])
    found = [(item.value.kind, item.value.country) for item in facts.application_requirements.claims]
    assert found == ([expected] if expected else [])


@pytest.mark.parametrize(("quote", "country", "expected"), [
    ("Northstar AI is headquartered in Lisbon, Portugal.", "Portugal", "PT"),
    # A home base needs its own wording: an office is not headquarters.
    ("Our engineers work from the Lisbon, Portugal office.", "Portugal", None),
    ("Northstar AI is headquartered in Lisbon, Portugal.", "Spain", None),
])
def test_the_employer_headquarters_needs_a_home_base_word_and_its_country_in_the_quote(quote, country, expected):
    reading = empty_reading(employer_hq_country={"country": country, "quote": quote})
    facts, _ = description_facts.ground(reading, quote)
    assert [claim.value for claim in facts.employer_hq_country.claims] == ([expected] if expected else [])


def test_a_language_level_is_a_word_of_the_quote_and_a_preferred_or_absent_language_is_no_claim():
    quote = "German is required, fluent in speech."
    readings = [{"language": "German", "level": "required", "quote": quote},
                {"language": "German", "level": "fluent", "quote": quote},
                {"language": "French", "level": None, "quote": quote},
                {"language": "English", "level": None, "quote": "English is a plus."}]
    facts, _ = description_facts.ground(empty_reading(required_languages=readings), quote + "\nEnglish is a plus.")
    assert [claim.value.text for claim in facts.required_languages.claims] == ["German", "German, fluent"]


def test_an_employment_type_and_a_payroll_claim_need_their_words_in_the_quote():
    quote = "Contract rate: USD 10,000 - 20,000."
    reading = empty_reading(employment={"employment_types": [
        {"type": "internship", "quote": quote}, {"type": "contract", "quote": quote}],
        "local_payroll_only": {"local_payroll_only": True, "quote": quote}})
    facts, _ = description_facts.ground(reading, POSTING["description"])
    assert [claim.value for claim in facts.employment_types.claims] == ["contract"]
    assert facts.local_payroll_only.state == "unstated"


# The incident set covers ranges whose period and market code verifies. These are the readings it does not hold.
@pytest.mark.parametrize("claim, expected", [
    # Code reads the period from the quote, so the model returns none.
    (pay("Pay: USD 90,000 - 120,000 per year.", minimum="90,000", maximum="120,000", currency="USD"),
     {"minimum": Decimal(90000), "maximum": Decimal(120000), "currency": "USD", "period": "annual", "market": None}),
    # A quote that states no period leaves it unset, so check shows the range as unverified.
    (pay("Contract rate: USD 10,000 - 20,000.", minimum="10,000", maximum="20,000", currency="USD"),
     {"minimum": Decimal(10000), "maximum": Decimal(20000), "currency": "USD", "period": None, "market": None}),
    # An amount that is only part of one in the quote is not kept.
    (pay("Pay: USD 90,000 - 120,000 per year.", minimum="90", maximum="120,000", currency="USD"),
     {"minimum": None, "maximum": Decimal(120000), "currency": "USD", "period": "annual", "market": None}),
    # An amount copied with its currency marker is still the amount the quote writes.
    (pay("Pay: USD 90,000 - 120,000 per year.", minimum="USD 90,000", maximum="USD 120,000", currency="USD"),
     {"minimum": Decimal(90000), "maximum": Decimal(120000), "currency": "USD", "period": "annual", "market": None}),
    # A bare dollar sign reads as USD, and only an explicit marker verifies the period.
    (pay("Compensation: $5,000 - $7,000 per month.", minimum="5,000", maximum="7,000", currency="$"),
     {"minimum": Decimal(5000), "maximum": Decimal(7000), "currency": "USD", "period": None, "market": None}),
    # A market that code cannot map to countries leaves the range unverified.
    (pay("For hires in DACH the range is USD 60,000 - 80,000 per year.", minimum="60,000", maximum="80,000",
         currency="USD", market=["DACH"]),
     {"minimum": Decimal(60000), "maximum": Decimal(80000), "currency": "USD", "period": None, "market": None}),
    # A model copies the market with the words around it, and code reads the place inside.
    *[(pay("For US-based hires the range is USD 60,000 - 80,000 per year.", minimum="60,000", maximum="80,000",
           currency="USD", market=[market]),
       {"minimum": Decimal(60000), "maximum": Decimal(80000), "currency": "USD", "period": "annual",
        "market": ["US"]}) for market in ("US", "US-based", "US-based hires")],
    # A market the model leaves out while the quote names one cannot be read as every market, so the range stays
    # unverified. A quote that names no market is global.
    *[(pay(quote, minimum="60,000", maximum="80,000", currency="USD"),
        {"minimum": Decimal(60000), "maximum": Decimal(80000), "currency": "USD", "period": None, "market": None})
      for quote in ("For US-based hires the range is USD 60,000 - 80,000 per year.",
                    "Hires in Brazil earn USD 60,000 - 80,000 per year.",
                    "For hires in LATAM the range is USD 60,000 - 80,000 per year.")],
    (pay("Join us: USD 60,000 - 80,000 per year.", minimum="60,000", maximum="80,000", currency="USD"),
     {"minimum": Decimal(60000), "maximum": Decimal(80000), "currency": "USD", "period": "annual", "market": None}),
    # A market the quote does not write is not stated, so it neither verifies nor blocks the period.
    (pay("Pay: USD 90,000 - 120,000 per year.", minimum="90,000", maximum="120,000", currency="USD",
         market=["anywhere"]),
     {"minimum": Decimal(90000), "maximum": Decimal(120000), "currency": "USD", "period": "annual", "market": None}),
    # PayRange needs a currency, so a range whose currency the quote does not write is no claim.
    (pay("Pay: USD 90,000 - 120,000 per year.", minimum="90,000", maximum="120,000", currency="EUR"), None),
    # A bare dollar sign is not the one in "R$", and amounts out of order are no range.
    (pay("Salário: R$ 10.000 - R$ 15.000 por mês.", minimum="10.000", maximum="15.000", currency="$"), None),
    (pay("Salário: R$ 10.000 - R$ 15.000 por mês.", minimum="10.000", maximum="15.000", currency="R$"),
     {"minimum": Decimal(10000), "maximum": Decimal(15000), "currency": "BRL", "period": None, "market": None}),
    (pay("Pay: USD 90,000 - 120,000 per year.", minimum="120,000", maximum="90,000", currency="USD"), None),
])
def test_pay_keeps_the_period_only_when_code_finds_it_in_the_quote(claim, expected):
    facts, dropped = description_facts.ground(empty_reading(pay=[claim]), POSTING["description"])
    assert not dropped
    if expected is None:
        assert facts.pay.state == "unstated"
        return
    assert facts.pay.claims[0].value.model_dump() == expected


def anywhere(quote):
    """The anywhere phrase the quote holds, as the model copies it."""
    return next((word for word in description_facts.ANYWHERE_PHRASES if description_facts.in_quote(word, quote)), "")


def places(codes, quote):
    """Each country as the quote writes it. A country the quote does not name is left out, as a model would."""
    words = [(code, [description_facts.country_data.COUNTRIES["names"][code], code, "U.S.", "Brasil"]) for code in codes or []]
    found = [next((word for word in options if description_facts.in_quote(word, quote)
                   and description_facts.country(word) == code), None) for code, options in words]
    return [word for word in found if word]


def scripted_reading(case):
    """A reply that states every description claim the incident set expects."""
    reading = empty_reading().model_dump()
    for field, fact in case["expected_facts"].items():
        for claim in fact.get("claims", []):
            value, quote = claim["value"], claim["quote"]
            if claim["source"] != "description":
                continue
            if field == "work_options":
                area = value["hiring_area"]
                quote, _, area_quote = quote.partition(PASSAGE_MARK)
                names = places(area, area_quote or quote) if isinstance(area, list) else []
                reading[field].append(option(
                    value["mode"], quote, hiring_area=[anywhere(quote)] if area == "anywhere" else names,
                    area_quote=area_quote or None,
                    worksites=value["worksites"], attendance=value["attendance"],
                    zone_words=quote[:40].rsplit(" ", 1)[0] if value["located_utc_range"] else None))
            elif field == "application_requirements":
                name = next(iter(places([value["country"]], quote)), None)
                reading[field].append(requirement(value["kind"], name, quote))
            elif field == "required_languages":
                language, _, level = value["text"].partition(", ")
                reading[field].append({"language": language, "level": level or None, "quote": quote})
            elif field == "local_payroll_only":
                reading["employment"][field] = {
                    field: value, "quote": quote}
            elif field == "pay":
                amounts = {name: f"{value[name]:,}" if value[name] else None for name in ("minimum", "maximum")}
                reading[field].append(pay(quote, **amounts, currency="USD" if "USD" in quote else "$",
                                          market=places(value["market"], quote) or None))
            elif field == "role_level":
                reading[field] = {"quote": quote}
            elif field == "primary_work":
                reading[field].append({"quote": quote})
            else:
                reading["duties_and_skills"]["statements"].append(
                    {"kind": "duty" if field == "mandatory_duties" else "skill", "marker": None, "quote": quote})
    return reading


def test_target_scores_the_incident_set_and_run_agreement(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    fixture = json.loads((cli.Path(__file__).parents[1] / "fixtures/posting_facts_eval.json").read_text())
    by_id = {case["id"]: case for case in fixture["cases"]}
    dispatch = Recorder.dispatch

    def scripted_reply(self, calls, measurement, maximum, live_call):
        def reply():
            case = by_id[calls.case_id.partition("#")[0]]
            reading = scripted_reading(case)
            # The model adds a statement it cannot quote in one case, and changes its answer on a repeat.
            if case["id"] == "rule-declined-duty-optional":
                reading["primary_work"].append({"quote": "You also mentor the analytics team."})
                if calls.case_id.endswith("#2"):
                    reading["duties_and_skills"]["statements"].append(
                        {"kind": "skill", "marker": None, "quote": "Joining the on-call rotation is optional."})
            return {"parsed": reading, "raw": None, "raw_parsed_model": False, "parsing_error": None,
                    "raised": False, "dollars": 0.0004, "latency_ms": 900, "input_tokens": 1000,
                    "output_tokens": 200}
        return dispatch(self, calls, measurement, maximum, reply)

    monkeypatch.setattr(Recorder, "dispatch", scripted_reply)
    recording, report = tmp_path / "recording", tmp_path / "recording" / "report.json"
    assert cli.main(["description_facts", "--record", str(recording), "--repeat", "3", "--out", str(report)]) == 0

    result = json.loads(report.read_text())
    quality = result["quality"]
    assert result["header"]["dataset"] == "tests/fixtures/posting_facts_eval.json"
    assert result["coverage"]["completed"] == 3 * len(fixture["cases"])
    # The references state some facts the quote cannot back: a country the quote spells in another language
    # ("Brasil"), a country named in another sentence than the declined sponsorship, and modes the quote only implies
    # ("You can live between UTC-8 and UTC-6"). Code leaves those unstated, so they read as missed, and the first two
    # as a wrong value where the reference has a country.
    assert quality["primary_errors"] == 3
    assert {case.partition("#")[0] for case in quality["cases_with_wrong_fact"]} == {
        "rule-sponsorship-declined-in-description"}
    assert {name for name, field in quality["by_field"].items() if field["wrong"]} == {
        "application_requirements"}
    assert quality["by_field"]["primary_work"]["dropped_quotes"] == 3
    assert quality["agreement"]["duties_and_skills"]["differing"] == ["rule-declined-duty-optional"]
    assert quality["agreement"]["work_options"]["share"] == 1
    # Each posting takes a detail call, and a location call only when its description names a work mode.
    assert quality["tokens_per_posting"] == {"input_tokens": 1700, "output_tokens": 340}


DUTIES = ("Responsibilities\n"
          "As a Principal AI Engineer you own the agents, and you join customer demos a few times a quarter.\n"
          "Requirements\n"
          "- Three years of production Kotlin.\n"
          "- On-call one week in six.\n"
          "Nice to have: Rust.\n"
          "Joining the guild is optional.\n"
          "Native fluency in Spanish is required.")


def statement(kind, quote, marker=None):
    return {"kind": kind, "marker": marker, "quote": quote}


def test_code_decides_the_duty_and_skill_bucket_from_the_marker_words_and_keeps_one_quote_per_sentence():
    reading = empty_reading(duties_and_skills={"statements": [
        # No marker: a description of the work, not a required duty or skill.
        statement("duty", "you own the agents"),
        statement("skill", "Three years of production Kotlin.", "Requirements"),
        statement("duty", "On-call one week in six.", "Requirements"),
        statement("skill", "Rust", "Nice to have"),
        statement("duty", "Joining the guild is optional.", "optional"),
        statement("skill", "Spanish is required"),
        # A fragment of a sentence already reported widens to the same sentence and counts once.
        statement("skill", "Native fluency in Spanish"),
    ]}, role_level={"quote": "As a Principal AI Engineer you own the agents"},
        primary_work=[{"quote": "you own the agents"}, {"quote": "you join customer demos a few times a quarter"}])

    facts, dropped = description_facts.ground(reading, DUTIES)

    texts = {name: [claim.quote for claim in getattr(facts, name).claims]
             for name in ("mandatory_duties", "required_skills", "preferred_skills", "primary_work")}
    assert texts["mandatory_duties"] == ["On-call one week in six."]
    assert texts["required_skills"] == ["Three years of production Kotlin.", "Native fluency in Spanish is required."]
    assert texts["preferred_skills"] == ["Nice to have: Rust."]
    # One sentence stays one statement however the model cut it.
    assert texts["primary_work"] == ["As a Principal AI Engineer you own the agents, and you join customer demos a few "
                                     "times a quarter."]
    assert facts.role_level.claims[0].value == "staff_principal"
    assert not dropped


@pytest.mark.parametrize("kind, quote, marker, description, field", [
    # A marker word counts as a word, not as the letters inside another one.
    ("skill", "You essentially own the pipelines.", None, "You essentially own the pipelines.", None),
    ("skill", "Experience with Rust is an advantage.", None, "Experience with Rust is an advantage.",
     "preferred_skills"),
    ("duty", "You must join the on-call rotation.", None, "You must join the on-call rotation.", "mandatory_duties"),
    # A quote without its sentence's marker word is the same statement as the whole sentence.
    ("skill", "Fluent German", None, "Fluent German is required.", "required_skills"),
    # A marker counts only when the description holds it at or before the sentence.
    ("skill", "Kotlin", "Requirements", "Requirements\nKotlin", "required_skills"),
    ("skill", "Kotlin", "Requirements", "Kotlin\nRequirements", None),
])
def test_a_marker_word_is_a_whole_word_of_the_sentence_or_of_the_text_before_it(kind, quote, marker, description,
                                                                                field):
    facts, _ = description_facts.ground(
        empty_reading(duties_and_skills={"statements": [statement(kind, quote, marker)]}), description)
    assert [name for name in ("mandatory_duties", "required_skills", "preferred_skills")
            if getattr(facts, name).claims] == ([field] if field else [])


@pytest.mark.parametrize("quote, level", [
    ("This is a mid-level role.", "mid"), ("We hire a Junior Backend Developer.", "entry"),
    ("Engenheiro de Dados Sênior", "senior"), ("Staff Engineer, Data Platform", "staff_principal"),
    # Two levels, or no level word, state no level. Years and scope never decide.
    ("Senior or Staff engineers apply.", None), ("Five years of experience owning a platform.", None),
    ("Our staff members work remotely.", None),
])
def test_the_role_level_is_the_level_word_in_the_quote(quote, level):
    assert description_facts.level_in(quote) == level


def test_the_private_sample_scores_confirmed_rows_with_regions_read_like_the_step(monkeypatch, tmp_path):
    monkeypatch.setattr(recordings, "PRIVATE_EVALS", tmp_path)
    case = {"id": "a1", "employer": "Acme", "workspace": "w", "title": "Data Engineer",
            "posting": {"description": "Fully remote within Brazil and South America.\n" + POSTING["description"]}}
    (tmp_path / "sample.json").write_text(json.dumps({"version": SAMPLE_VERSION, "cases": [case, {**case, "id": "b2"}]}))
    (tmp_path / "review.csv").write_text(
        "case_id,modes_offered,remote_hiring_area,authorization_country,confirmed\n"
        "a1,remote,Brazil; South America,United States,yes\n"
        "b2,remote,Nowhere Land,,\n")
    args = SimpleNamespace(dataset=str(tmp_path), workspace=None, current_brief=False)

    [sample] = target.cases(args)
    reading = empty_reading(
        work_options=[option("remote", "Fully remote within Brazil and South America.",
                             hiring_area=["Brazil", "South America"])],
        application_requirements=[requirement("work_authorization", "United States",
                                              "authorized to work in the United States")])
    scored = target.score(sample, description_facts.ground(reading, sample["input"]["description"]))

    assert sample["id"] == "a1" and "BR" in sample["expected"]["sample"]["remote_hiring_area"]
    assert scored["missed"] == {"modes": 0, "remote_hiring_area": 0, "authorization_country": 0}
    assert scored["wrong"] == {"modes": 0, "remote_hiring_area": 0, "authorization_country": 0}


ADVERSARIAL_PAY = [
    # Pay tiers: an amount after a short label states pay, not a way to work, however much of it the quote holds.
    ("U.S. Remote: $100,000–$120,000", "U.S. Remote: $100,000–$120,000", None),
    ("U.S. Remote: $100,000–$120,000", "U.S. Remote:", None),
    ("U.S. Remote: $100,000–$120,000", "U.S. Remote", None),
    ("Remote (U.S. only): $100,000–$120,000", "Remote (U.S. only)", None),
    ("Remote (U.S. only): $100,000–$120,000", "Remote (U.S.", None),
    ("Remote, Canada:\nCAD 200,000 - 240,000", "Remote, Canada:", None),
    ("Remote (Regardless of Location): $286,200 - $326,700 per year", "Remote (Regardless of Location)", None),
    ("Remote - EU: €70,000 - €80,000", "Remote - EU", None),
    ("Remote U.K.: £60,000", "Remote U.K.", None),
    ("Remote, US: $120,000 - $150,000 + equity", "Remote, US", None),
    ("Compensation\nRemote: $100,000", "Remote", None),
    # Statements beside a separate pay sentence keep their mode wherever the quote ends.
    ("Fully remote in Brazil. Salary: $100,000 per year.", "Fully remote in Brazil.", ("remote", ["BR"])),
    ("Fully remote in Brazil. Salary: $100,000 per year.", "Fully remote in Brazil. Salary: $100,000 per year.",
     ("remote", ["BR"])),
    ("Fully remote in Peru. $100,000 per year.", "Fully remote in Peru.", ("remote", ["PE"])),
    ("Fully remote in Peru. $100,000 per year.", "Fully remote in Peru. $100,000 per year.", ("remote", ["PE"])),
    ("Salary: USD 100,000 per year. This role is fully remote within Chile.", "This role is fully remote within Chile.",
     ("remote", ["CL"])),
    ("This role is remote in Mexico.\nPay: MXN 900,000", "This role is remote in Mexico.", ("remote", ["MX"])),
    ("Remote:\nFully remote in Mexico. Salary: $90,000", "Remote:\nFully remote in Mexico.", ("remote", ["MX"])),
    # A mode beside an amount in one statement may be either, so it is an uncertain option, which can keep a posting
    # it fits but never rule one out.
    ("Fully remote within Brazil (salary $100,000–$120,000).", "Fully remote within Brazil", "unsure"),
    ("Fully remote within Brazil (salary $100,000–$120,000).", "Fully remote within Brazil (salary $100,000–$120,000).",
     "unsure"),
    ("Fully remote within Brazil - $100,000 per year", "Fully remote within Brazil", "unsure"),
    ("fully remote in brazil. salary: $100,000", "fully remote in brazil.", "unsure"),
    ("Location: Remote (US) | Salary: $150,000", "Location: Remote (US)", "unsure"),
    ("Remote (Brazil) — R$ 20.000 por mês", "Remote (Brazil)", "unsure"),
    ("We are a remote company; salary $90,000 - $110,000.", "We are a remote company", "unsure"),
    ("This role is fully remote in Brazil, with annual pay of USD 100,000.", "This role is fully remote in Brazil",
     "unsure"),
]


@pytest.mark.parametrize("line, quote, expected", ADVERSARIAL_PAY)
def test_pay_beside_a_work_mode_never_drops_it_silently(line, quote, expected):
    description = f"Platform Engineer\nOwn the data platform.\n{line}\nApply on our site."
    area = next((place for place in ("Brazil", "Peru", "Chile", "Mexico", "US", "Canada", "EU") if place in quote), None)
    claim = option("remote", quote, hiring_area=[area] if area else [])
    facts, dropped = description_facts.ground(empty_reading(work_options=[claim]), description)
    assert not dropped
    found = [(item.value.mode, item.value.hiring_area, item.value.uncertain) for item in facts.work_options.claims]
    if expected == "unsure":
        assert found == [("remote", description_facts.countries([area], parts=True) if area else None, True)]
    else:
        assert found == ([(*expected, False)] if expected else [])



@pytest.mark.parametrize("mode, area_quote, place", [
    ("remote", "Our headquarters are in Austin, United States.", "United States"),
    ("remote", "Our company is based in the United States.", "United States"),
    ("remote", "You will visit our office in the United States once a year.", "United States"),
    ("remote", "For candidates based in the United States, the salary is USD 100,000 per year.", "United States"),
    ("remote", "For candidates in the United States, compensation depends on experience.", "United States"),
    ("hybrid", "This role is open to candidates based in Brazil.", "Brazil"),
    # A preference says who is favored, not who can apply.
    ("remote", "Candidates in the United States are preferred.", "United States"),
])
def test_only_a_remote_option_takes_its_area_from_a_passage_that_says_who_can_apply(mode, area_quote, place):
    description = f"Type: {mode.title()}\n{area_quote}"
    # Quoting only the first words of a pay statement leaves it a pay statement.
    area_quote = area_quote.split(",")[0] if "compensation" in area_quote else area_quote
    reading = description_facts.LocationReading.model_validate({"work_options": [
        option(mode, f"Type: {mode.title()}", hiring_area=[place],
               area_quote=area_quote)]})
    assert description_facts.ground(reading, description)[0].work_options.claims[0].value.hiring_area is None


@pytest.mark.parametrize("pay", ["The salary is USD 100,000 per year.", "Compensation depends on experience."])
def test_an_eligibility_sentence_beside_a_pay_sentence_still_gives_the_area(pay):
    passage = f"This role is open to candidates based in Brazil. {pay}"
    reading = description_facts.LocationReading.model_validate({"work_options": [
        option("remote", "Type: Remote", hiring_area=["Brazil"], area_quote=passage)]})
    claim = description_facts.ground(reading, f"Type: Remote\n{passage}")[0].work_options.claims[0]
    assert claim.value.hiring_area == ["BR"] and passage in claim.quote


def test_code_detects_the_language_of_a_long_enough_description():
    portuguese = ("Procuramos uma pessoa engenheira de dados para construir e manter os pipelines da empresa, com foco "
                  "em qualidade, confiabilidade e documentação das informações usadas por todos os times.")
    assert description_facts.posting_language(portuguese) == "pt"
    assert description_facts.posting_language("Remote data role.") is None


@pytest.mark.parametrize(("portuguese", "english", "language"), [(3, 1, "pt"), (2, 1, None), (0, 2, "en")])
def test_a_posting_language_is_the_one_holding_three_quarters_of_the_words(portuguese, english, language):
    def section(text):
        return " ".join((text * 6).split()[:description_facts.LANGUAGE_SECTION_WORDS])

    pt = section("Estamos em busca de uma pessoa engenheira de dados para construir pipelines de ingestão e "
                 "disponibilização de dados em larga escala, com foco em confiabilidade e governança.")
    en = section("We are looking for a data engineer to build ingestion pipelines and deliver data at scale, "
                 "with a focus on reliability and governance across the whole platform.")
    assert description_facts.posting_language(" ".join([pt] * portuguese + [en] * english)) == language


@pytest.mark.parametrize(("text", "silent"), [
    ("Own the warehouse and its batch pipelines.", True),
    ("Tjänsten utförs på distans.", False),  # A Swedish mode word.
    ("We are remotely hiring.", False),
    ("Our onsiteless brand.", True),  # A word that only contains a mode word.
])
def test_a_location_read_asks_no_model_when_the_description_names_no_work_mode(monkeypatch, text, silent):
    monkeypatch.setattr(description_facts, "invoke_openai_responses", lambda *_a, **_k: pytest.fail("Called the model"))
    assert description_facts.location_silent({"description": text}) is silent
    if silent:
        facts, _ = description_facts.read({"title": "Engineer", "description": text}, description_facts.LOCATION_STEP)
        assert facts.work_options.state == "unstated"


def test_the_location_read_sees_the_opening_and_the_passages_around_mode_and_place_words():
    filler = [f"Duty {number}: keep the pipelines that feed the warehouse healthy." for number in range(40)]
    description = "\n".join([
        "About us: we build data tools.", *filler[:30], "Benefits:", "Free lunch.", "Gym.",
        "A hybrid schedule, 3 days in our Lisbon office.", "Dental plan.", "Pension.", "Snacks.",
        *filler[30:], "Candidates must reside in Portugal.", "Equal opportunity employer."])
    passages = description_facts.location_passages(description)
    opening = description[:description_facts.LOCATION_HEAD_CHARS]
    assert passages.startswith(opening)
    assert passages[len(opening):].split("\n\n")[1:] == [
        "Benefits:\nFree lunch.\nGym.\nA hybrid schedule, 3 days in our Lisbon office.\nDental plan.\nPension.",
        "Candidates must reside in Portugal.\nEqual opportunity employer."]
    # A short description is read whole.
    assert description_facts.location_passages("Remote within Brazil.") == "Remote within Brazil."
    # The opening ends with the line it cuts, and a place line keeps the line that finishes it.
    edge = "x" * (description_facts.LOCATION_HEAD_CHARS - 3)
    passages = description_facts.location_passages(f"{edge}\nRemote role.\n{chr(10).join(filler)}\nYou must reside in:\n"
                                                    "Brazil.\nDental plan.")
    assert passages.split("\n\n") == [f"{edge}\nRemote role.", "You must reside in:\nBrazil."]

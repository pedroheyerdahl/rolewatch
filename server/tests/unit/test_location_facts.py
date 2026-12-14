from rolewatch import location_facts

POSTING = {"title": "Data Engineer", "location": "USA, GA, Atlanta",
           "description": "Build pipelines.\nThis role is fully remote within Canada."}


def ground(*options):
    reading = location_facts.LocationReading.model_validate({"options": [
        {"quote": quote, "mode": mode, "places": [{"words": words, "country": code} for words, code in places]}
        for quote, mode, places in options]})
    return [(claim.source, claim.value.model_dump(exclude_defaults=True))
            for claim in location_facts.ground(reading, POSTING).work_options.claims]


def test_options_keep_the_source_their_quote_comes_from():
    assert ground(("USA, GA, Atlanta", None, [("Atlanta", "US")]),
                  ("fully remote within Canada", "remote", [("Canada", "CA")])) == [
        # Beside a placed remote option, a site with no mode may be an office of another mode, so it is uncertain.
        ("board_field", {"worksites": ["Atlanta"], "worksite_countries": ["US"], "hiring_area": ["US"],
                         "uncertain": True}),
        ("description", {"mode": "remote", "hiring_area": ["CA"]})]
    assert ground(("USA, GA, Atlanta", None, [("Atlanta", "US")])) == [
        ("board_field", {"worksites": ["Atlanta"], "worksite_countries": ["US"], "hiring_area": ["US"]})]


def test_a_bare_country_says_where_not_how():
    posting = {**POSTING, "location": "Brazil"}
    reading = location_facts.LocationReading.model_validate({"options": [
        {"quote": "Brazil", "mode": None, "places": [{"words": "Brazil", "country": "BR"}]}]})
    [option] = location_facts.ground(reading, posting).work_options.claims
    assert option.value.model_dump(exclude_defaults=True) == {"hiring_area": ["BR"]}


def test_a_quote_the_posting_lacks_is_dropped():
    assert ground(("Remote, Brazil", "remote", [("Brazil", "BR")])) == []


def test_a_place_its_quote_lacks_never_places_the_option():
    # The remote option stays, unplaced; a site whose place cannot be checked is no site.
    assert ground(("fully remote within Canada", "remote", [("Brazil", "BR")]),
                  ("USA, GA, Atlanta", "onsite", [("Boston", "US")])) == [("description", {"mode": "remote"})]


def test_regions_worldwide_phrases_and_alternatives_make_one_remote_option():
    posting = {**POSTING, "location": "Remote - Latin America | Remote - Worldwide"}
    reading = location_facts.LocationReading.model_validate({"options": [
        {"quote": "Remote - Latin America", "mode": "remote", "places": [{"words": "Latin America", "country": None}]},
        {"quote": "fully remote within Canada", "mode": "remote", "places": [{"words": "Canada", "country": "CA"}]}]})
    [option] = location_facts.ground(reading, posting).work_options.claims
    assert {"BR", "CA"} <= set(option.value.hiring_area)
    reading.options[1].places[0].words, reading.options[1].quote = "Worldwide", "Remote - Worldwide"
    reading.options[1].places[0].country = None
    [option] = location_facts.ground(reading, posting).work_options.claims
    assert option.value.hiring_area == "anywhere"

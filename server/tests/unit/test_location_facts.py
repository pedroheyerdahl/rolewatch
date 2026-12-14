from rolewatch import location_facts

POSTING = {"title": "Data Engineer", "location": "USA, GA, Atlanta",
           "description": "Build pipelines.\nThis role is fully remote within Canada."}


def ground(*options, location=POSTING["location"], description=POSTING["description"]):
    reading = location_facts.LocationReading.model_validate({"options": [
        {"quote": quote, "mode": mode, "places": [{"words": words, "country": code} for words, code in places]}
        for quote, mode, places in options]})
    return [(claim.source, claim.value.model_dump(exclude_defaults=True))
            for claim in location_facts.ground(
        reading, {**POSTING, "location": location, "description": description}).work_options.claims]


def test_options_keep_the_source_their_quote_comes_from():
    assert ground(("USA, GA, Atlanta", None, [("Atlanta", "US")]),
                  ("fully remote within Canada", "remote", [("Canada", "CA")])) == [
        # Beside a placed remote option, a site with no mode may be an office of another mode, so it is uncertain.
        ("board_field", {"worksites": ["Atlanta"], "worksite_countries": ["US"], "hiring_area": ["US"],
                         "uncertain": True}),
        ("description", {"mode": "remote", "hiring_area": ["CA"]})]
    assert ground(("USA, GA, Atlanta", None, [("Atlanta", "US")])) == [
        ("board_field", {"worksites": ["Atlanta"], "worksite_countries": ["US"], "hiring_area": ["US"]})]
    # A bare country says where, not how.
    assert ground(("Brazil", None, [("Brazil", "BR")]), location="Brazil") == [("board_field", {"hiring_area": ["BR"]})]
    assert ground(("BR", None, [("BR", "BR")]), location="BR") == [("board_field", {"hiring_area": ["BR"]})]


def test_only_quotes_and_places_the_posting_holds_count():
    # A quote the posting lacks is dropped. A remote option whose place is not in its quote stays, unplaced; a site
    # whose place cannot be checked is no site.
    assert ground(("Remote, Brazil", "remote", [("Brazil", "BR")]),
                  ("fully remote within Canada", "remote", [("Brazil", "BR")]),
                  ("USA, GA, Atlanta", "onsite", [("Boston", "US")])) == [("description", {"mode": "remote"})]


def test_a_place_stated_only_as_a_pay_tier_is_uncertain():
    tiers = "Build pipelines.\nRemote (US): $150,000 - $180,000\nRemote (Canada): CA$140,000 - CA$170,000"
    assert ground(("Remote (US): $150,000 - $180,000", "remote", [("US", "US")]), description=tiers) == [
        ("description", {"mode": "remote", "hiring_area": ["US"], "uncertain": True})]
    # A mode stated only beside an amount is uncertain too.
    mixed = "This role is fully remote (salary $100,000)."
    assert ground((mixed, "remote", []), description=f"Build.\n{mixed}") == [
        ("description", {"mode": "remote", "uncertain": True})]
    # A quote that spans a statement and a pay tier keeps the tier's country uncertain.
    spanning = "This role is fully remote within Canada.\nRemote (US): $150,000 - $180,000"
    assert ground((spanning, "remote", [("Canada", "CA"), ("US", "US")]), description=f"Build.\n{spanning}") == [
        ("description", {"mode": "remote", "hiring_area": ["CA", "US"], "uncertain": True})]
    # A pay tier's area doesn't stand in for a remote option the posting states without one.
    assert ground(("Remote (US): $150,000 - $180,000", "remote", [("US", "US")]),
                  ("fully remote", "remote", []), description=f"{tiers}\nThis role is fully remote.") == [
        ("description", {"mode": "remote"}),
        ("description", {"mode": "remote", "hiring_area": ["US"], "uncertain": True})]
    # Beside a certain remote area, the pay tier's stays its own uncertain option.
    assert ground(("Remote (US): $150,000 - $180,000", "remote", [("US", "US")]),
                  ("fully remote within Canada", "remote", [("Canada", "CA")]),
                  description=f"{tiers}\nThis role is fully remote within Canada.") == [
        ("description", {"mode": "remote", "hiring_area": ["US"], "uncertain": True}),
        ("description", {"mode": "remote", "hiring_area": ["CA"]})]


def test_regions_worldwide_phrases_and_alternatives_make_one_remote_option_per_source():
    labels = "Remote - Latin America | Remote - Canada | Remote - Worldwide"
    [(_, option)] = ground(("Remote - Latin America", "remote", [("Latin America", None)]),
                           ("Remote - Canada", "remote", [("Canada", "CA")]), location=labels)
    assert {"BR", "CA"} <= set(option["hiring_area"])
    # Labels and the description that name different areas stay apart, so the rules see the disagreement.
    assert [source for source, _ in ground(("Remote - Latin America", "remote", [("Latin America", None)]),
                                           ("fully remote within Canada", "remote", [("Canada", "CA")]),
                                           location=labels)] == ["board_field", "description"]
    assert ground(("Remote - Latin America", "remote", [("Latin America", None)]),
                  ("Remote - Worldwide", "remote", [("Worldwide", None)]), location=labels) == [
        ("board_field", {"mode": "remote", "hiring_area": "anywhere"})]
    # A worldwide place with no mode says where, not how.
    assert ground(("Remote - Worldwide", None, [("Worldwide", None)]), location=labels) == [
        ("board_field", {"hiring_area": "anywhere"})]
    # A worldwide phrase doesn't vouch for a place the quote lacks.
    assert ground(("Remote - Worldwide", "remote", [("Worldwide", None), ("Brazil", "BR")]), location=labels) == [
        ("board_field", {"mode": "remote"})]

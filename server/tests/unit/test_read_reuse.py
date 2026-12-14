import re

from rolewatch import ai_steps, description_facts, read_reuse
from rolewatch.read_reuse import Kept, Saved

STEP = description_facts.LOCATION_STEP
QUOTE = "This is a fully remote role open to candidates in Brazil."


def reading():
    return {"work_options": [{"quote": QUOTE, "mode": "remote", "area_basis": "hiring", "area_quote": None, "zone_quote": None, "countries": ["BR"],
                              "hiring_area": ["BR"], "worksites": [], "zone_words": None, "attendance": None}]}


def test_a_saved_reading_keeps_passages_the_description_holds_as_spans():
    value = description_facts.LocationReading.model_validate(reading())
    kept = description_facts.kept_reading(value, f"Intro.\n{QUOTE}")
    assert kept["work_options"][0]["quote"] == {"$at": [7, 7 + len(QUOTE)]}
    assert kept["work_options"][0]["hiring_area"] == ["BR"]
    assert description_facts.saved_reading(STEP, kept, f"Intro.\n{QUOTE}") == value
    # Postgres cannot store a NUL, so a reading holding one is not kept and the facts save alone.
    value.work_options[0].worksites = ["Ber\x00lin"]
    assert description_facts.kept_reading(value, QUOTE) is None


def test_a_reply_change_rereads_only_the_postings_it_names_and_unknown_digests_never_carry(monkeypatch):
    current = ai_steps.reading_digests([STEP])[STEP]
    hybrid = re.compile(r"\bhybrid\b", re.I)
    monkeypatch.setitem(read_reuse.KEPT, STEP, (Kept("f" * 64, text=hybrid),))
    posting = {"title": "Data Engineer", "description": QUOTE}
    saved = [Saved("f" * 64, description_facts.PostingFacts(), "0" * 64, reading())]
    carried = read_reuse.carried(STEP, saved, posting)
    # The kept reading is the reply the current prompt would give, so it is saved under the current reading digest.
    assert carried.reading_digest == current
    assert carried.facts.work_options.claims[0].value.hiring_area == ["BR"]
    assert read_reuse.carried(STEP, saved, {**posting, "title": "Hybrid engineer"}) is None
    assert read_reuse.carried(STEP, [saved[0]._replace(step_digest="9" * 64)], posting) is None
    assert read_reuse.carried(STEP, [], posting) is None

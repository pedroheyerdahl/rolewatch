import re

from rolewatch import ai_steps, description_facts, read_reuse
from rolewatch.read_reuse import Kept, Saved

STEP = description_facts.LOCATION_STEP
OLD = "1" * 64
QUOTE = "This is a fully remote role open to candidates in Brazil."


def posting(description=QUOTE, title="Data Engineer"):
    return {"title": title, "description": description}


def reading(quote=QUOTE, mode="remote", area=("Brazil",)):
    return {"work_options": [{"quote": quote, "mode": mode, "area_quote": None, "countries": [],
                              "hiring_area": list(area) if area else None, "worksites": [], "zone_words": None,
                              "attendance": None}]}


def grounded(value, description=QUOTE):
    return read_reuse.regrounded(STEP, value, description)


def areas(facts):
    return [claim.value.hiring_area for claim in facts.work_options.claims]


def test_a_saved_reading_keeps_passages_the_description_holds_as_spans():
    value = description_facts.LocationReading.model_validate(reading())
    kept = description_facts.kept_reading(value, f"Intro.\n{QUOTE}")
    assert kept["work_options"][0]["quote"] == {"$at": [7, 7 + len(QUOTE)]}
    assert kept["work_options"][0]["hiring_area"] == ["Brazil"]
    assert description_facts.saved_reading(STEP, kept, f"Intro.\n{QUOTE}") == value
    # Postgres cannot store a NUL, so a reading holding one is not kept and the facts save alone.
    value.work_options[0].worksites = ["Ber\x00lin"]
    assert description_facts.kept_reading(value, QUOTE) is None


def test_a_read_saved_without_its_reading_carries_unless_a_later_grounding_change_maps_its_places_differently(monkeypatch):
    places = read_reuse._names(["California", "Quebec"], ["NY"])
    monkeypatch.setitem(read_reuse.KEPT, STEP, (Kept(OLD, places=places),))
    facts = grounded(reading())
    assert read_reuse.carried(STEP, [Saved(OLD, facts, None, None)], posting()).facts == facts
    # The option's own quote names a place PR 444 maps differently.
    california = "This is a fully remote role open to candidates in California."
    moved = grounded(reading(california, area=("California",)), california)
    assert read_reuse.carried(STEP, [Saved(OLD, moved, None, None)], posting(california)) is None
    # A remote option with no hiring area may take one from a passage elsewhere that names such a place, accented or not.
    unplaced = grounded(reading("This is a fully remote role.", area=None), "This is a fully remote role.")
    elsewhere = "This is a fully remote role.\nYou must live in Québec."
    assert read_reuse.carried(STEP, [Saved(OLD, unplaced, None, None)], posting(elsewhere)) is None
    for joined in ("We hire NY-based candidates.", "Remote, NY-only."):
        based = f"This is a fully remote role.\n{joined}"
        assert read_reuse.carried(STEP, [Saved(OLD, unplaced, None, None)], posting(based)) is None
    assert read_reuse.carried(STEP, [Saved(OLD, unplaced, None, None)],
                              posting("This is a fully remote role.")) is not None


def test_a_reply_change_rereads_only_the_postings_it_names_and_unknown_digests_never_carry(monkeypatch):
    current = ai_steps.reading_digests([STEP])[STEP]
    hybrid = re.compile(r"\bhybrid\b", re.I)
    monkeypatch.setitem(read_reuse.KEPT, STEP, (Kept("f" * 64, text=hybrid),))
    saved = [Saved("f" * 64, grounded(reading()), "0" * 64, reading())]
    carried = read_reuse.carried(STEP, saved, posting())
    # The kept reading is the reply the current prompt would give, so it is saved under the current reading digest.
    assert (carried.reading_digest, areas(carried.facts)) == (current, [["BR"]])
    assert read_reuse.carried(STEP, saved, posting(QUOTE + "\nThis is a hybrid, high-ownership role.")) is None
    assert read_reuse.carried(STEP, [Saved("9" * 64, grounded(reading()), None, None)], posting()) is None
    assert read_reuse.carried(STEP, [], posting()) is None

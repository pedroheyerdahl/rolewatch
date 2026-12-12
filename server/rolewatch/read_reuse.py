"""Saved description reads that stay valid when a description step changes, so a change buys again only the reads it
can change.

A read keeps the model's reading beside the facts code grounded from it. When only the grounding refs change, such as a
new country name, the reading digest stays the same and the saved readings are grounded again for free. A change to
what the model replies (its prompt, reply schema, model, or settings) names in KEPT the postings it reads differently,
and every other posting keeps its earlier read. Reads saved before readings were kept carry their facts as saved,
across changes that name the places they could ground differently."""
import re
from typing import Any, NamedTuple

from . import ai_steps, description_facts, index_store, index_version, store
from .countries import COUNTRIES, folded, spellings
from .graph import FactStore
from .posting_facts import PostingFacts


class Kept(NamedTuple):
    """Reads saved under `step_digest` stay valid under the digest that replaced it, except for the postings the change
    reads differently. `text` names a reply change's postings, matched in the title and description. `places` names
    the places a grounding change maps differently, which only a read saved without its reading needs: it is matched
    in each option's quote, with any separate area passage it cites, and, for a remote option with no hiring area, in the whole description, where a separate
    passage may state its area. A change without `places` grounds as before."""
    step_digest: str
    text: re.Pattern | None = None
    places: re.Pattern | None = None


class Saved(NamedTuple):
    step_digest: str
    facts: PostingFacts
    reading_digest: str | None
    reading: dict | None


class Carried(NamedTuple):
    facts: PostingFacts
    reading_digest: str | None
    reading: dict | None


QUALIFIERS = f"{description_facts.PLACE_QUALIFIERS}|{description_facts.PART_QUALIFIERS}"


def _names(names, codes=()):
    """Whole names in any case, with or without accents, and codes in capitals as written, alone or joined by a hyphen
    to a word grounding strips from a place, as in "NY-based" or "NY-only"."""
    alternatives = "|".join(sorted({re.escape(spelled) for name in names for spelled in (name, folded(name))},
                                   key=len, reverse=True))
    pattern = rf"(?<!\w)(?i:{alternatives})(?!\w)"
    if codes:
        pattern += rf"|(?<![\w-])(?:{'|'.join(sorted(map(re.escape, codes), key=len, reverse=True))})(?:(?![\w-])|(?=-\s*(?i:{QUALIFIERS})))"
    return re.compile(pattern)


# PR 444 (2026-12-10) mapped official and former country names, names others write with `and` or `Saint`, the UAE, and
# US states and Canadian provinces by name or code. A place written any other way grounded the same before it.
_SUBDIVISIONS = [subdivision for subdivisions in COUNTRIES["subdivisions"].values()
                 for subdivision in subdivisions.items()]
PR_444_PLACES = _names(
    [*COUNTRIES["aliases"], "UAE", *(name for _, name in _SUBDIVISIONS),
     *(spelled for name in COUNTRIES["names"].values() for spelled in spellings(name) if spelled != name)],
    [code for code, _ in _SUBDIVISIONS])
# Each step's earlier digests whose reads stay valid, oldest first. An entry covers the change from its digest to the
# next entry's digest, or to the current one after the last entry, so a change appends the digest it replaces, and a
# change that every read must face again empties its step's entries.
# The passage reader (2026-12-11) sends the location read only the description's opening and the passages around its mode and
# place words, which kept every fact on the benchmark, so reads of the whole text stay valid. It also added Swedish
# mode words, which give the descriptions that name them new passages and new options.
SWEDISH_MODES = _names(["distans", "på distans", "distansarbete", "fjärrarbete", "arbeta hemifrån", "jobba hemifrån",
                       "hybridarbete", "hybridmodell", "på plats", "på kontoret", "på arbetsplatsen"])
# The European Union as a hiring area (2026-12-11) grounds to its member states, where it left the area unknown. The
# same change told the location read that "hybrid" describing a role's mix of duties states no mode; reads saved before
# it keep their reply, by Pedro's call, as it changed about 0.2% of hybrid reads.
EUROPEAN_UNION = _names(["European Union"], ["EU"])
KEPT = {
    description_facts.LOCATION_STEP: (
        Kept("21d945e81a7d3bfb58daf173eb31e5536366733f7a522d85dc6653d36137922b", places=PR_444_PLACES),
        Kept("93d15d85cdfbf7a3808d4687d8932122566b49196505f8da64585622430069a5", text=SWEDISH_MODES),
        Kept("342bcce47c91e4132ba2b7ed07e6cadffe1fec821b951d790532d05d1ed0920f", places=EUROPEAN_UNION),
    ),
    # The Swedish onsite words also ground the detail step's onsite attendance requirement. Saved readings ground again;
    # a read saved without its reading is read again only where the text names one.
    description_facts.STEP: (
        Kept("407c99d631bcc8c9ed4db58a1349c84d1dcbcd181ae0e771051b4b35c2144db3", text=SWEDISH_MODES),
        Kept("ebc5e53fd31497de5a8cbd05e4029aee46f706eaf223d0d026736efb263246e3", places=EUROPEAN_UNION),
    ),
}
# The slim detail reader retained the fields needed for grounding the full reply. A later grounding-only change
# can use that reply too. A prompt or schema change must make its own reuse decision.
REPLY_PREDECESSORS = {
    "377d70c737d12263a47287745017e0e2a407dba2f7b753db95ed168e9326e1ea":
        "432f52e38c98f6b0d57f36419efca2231988ed1f81368ef248fbe08b8a431314",
}


def lookup(step):
    """Saved fact revisions that may carry and compatible reply revisions, with the current reply first."""
    current = ai_steps.reading_digests([step])[step]
    previous = REPLY_PREDECESSORS.get(current)
    return [kept.step_digest for kept in KEPT.get(step, ())], (current, previous) if previous else (current,)


def regrounded(step, reading, description):
    return description_facts.ground(description_facts.saved_reading(step, reading, description), description)[0]


def names(places, text):
    """Whether the text names one of the places, with or without its accents, as the country reader folds them."""
    return places.search(text) is not None or places.search(folded(text)) is not None


def touched(facts, description, places):
    """Whether a grounding change that maps `places` differently could change these saved facts."""
    for claim in facts.work_options.claims:
        # The stored quote holds the option's own passage and any separate passage it took its hiring area from.
        if names(places, claim.quote):
            return True
        if claim.value.mode == "remote" and claim.value.hiring_area is None and names(places, description):
            return True
    return False


def carried(step, saved: list[Saved], posting: dict[str, Any]) -> Carried | None:
    """The facts the step's current digest takes from an earlier saved read of this posting, or None to read it."""
    _, reading_digests = lookup(step)
    description = posting["description"]

    def carry_reply(row):
        fields = description_facts.READINGS[step].model_fields
        reading = {field: value for field, value in row.reading.items() if field in fields}
        return Carried(regrounded(step, reading, description), reading_digests[0], reading)

    for reading_digest in reading_digests:
        for row in saved:
            if row.reading is not None and row.reading_digest == reading_digest:
                return carry_reply(row)
    by_digest = {row.step_digest: row for row in saved}
    text = f"{posting['title']}\n{description}"
    kept = KEPT.get(step, ())
    # The newest valid read wins. An older read faces every change a newer one does, so one change that reads this
    # posting differently ends the search.
    for index in reversed(range(len(kept))):
        if (row := by_digest.get(kept[index].step_digest)) is None:
            continue
        later = kept[index:]
        if any(change.text and change.text.search(text) for change in later):
            return None
        if row.reading is not None:
            # No later change requires a new read. Carry only the fields the current reply asks for.
            return carry_reply(row)
        if any(change.places and touched(row.facts, description, change.places) for change in later):
            return None
        return Carried(row.facts, None, None)
    return None


# The earlier reads of the given read keys that the step's current digest may carry.
EARLIER = """FROM rolewatch_index.saved_facts
    WHERE read_digest=ANY(%(keys)s) AND step_digest<>%(step)s
      AND (step_digest=ANY(%(digests)s) OR reading_digest=ANY(%(readings)s))"""


def earlier(step, keys):
    digests, reading_digests = lookup(step)
    return {"keys": list(keys), "step": ai_steps.facts_digest(step), "digests": digests, "readings": list(reading_digests)}


def saved(conn, step, keys) -> dict[str, list[Saved]]:
    found = {}
    for row in conn.execute(f"SELECT read_digest,step_digest,facts,reading_digest,reading {EARLIER}",
                            earlier(step, keys)):
        if (facts := index_version.saved_facts(row["facts"])) is not None:
            found.setdefault(row["read_digest"], []).append(
                Saved(row["step_digest"], facts, row["reading_digest"], row["reading"]))
    return found


def carry(conn, step, postings: dict[str, dict], *, save=True) -> dict[str, PostingFacts]:
    """Save the facts the step's current digest takes from earlier reads of these postings, keyed by read key, and
    return them. A read saved meanwhile stays. With save off, nothing is saved."""
    step_digest = ai_steps.facts_digest(step)
    rows = saved(conn, step, postings)
    kept = {key: result for key, found in rows.items() if (result := carried(step, found, postings[key])) is not None}
    for key, result in kept.items() if save else ():
        reading = None if result.reading is None else (result.reading_digest, result.reading)
        store.save_posting_facts(step_digest, key, result.facts, reading, conn=conn, replace=False)
    return {key: result.facts for key, result in kept.items()}


def carry_posting(step, read_digest, posting) -> PostingFacts | None:
    """The facts an earlier read of one posting still holds at the step's current digest, saved, or None."""
    with store.db(control=True) as conn:
        return carry(conn, step, {read_digest: posting}).get(read_digest)


# The saved fact reads every screening shares, for the worker and for a signed-out preview.
SAVED_FACTS = FactStore(store.saved_posting_facts, store.save_posting_facts, store.claim_posting_facts, carry_posting)


def carry_versions(conn, step, refs: dict[str, tuple], *, save=True) -> dict[str, PostingFacts]:
    """Carry earlier reads to these index versions, keyed by read key. Only versions with an earlier read load their
    text."""
    candidates = {row["read_digest"]: refs[row["read_digest"]]
                  for row in conn.execute(f"SELECT DISTINCT read_digest {EARLIER}", earlier(step, refs))}
    if not candidates:
        return {}
    postings = index_store.postings_for_facts(conn, candidates.values(), active=True)
    return carry(conn, step, {key: postings[ref] for key, ref in candidates.items()
                              if ref in postings and description_facts.read_key(postings[ref]) == key}, save=save)

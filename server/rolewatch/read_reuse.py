"""Saved description reads that stay valid when a description step changes, so a change buys again only the reads it
can change.

A read keeps the model's reading beside the facts code grounded from it. When only the grounding refs change, such as a
new country name, the reading digest stays the same and the saved readings are grounded again for free. A change to
what the model replies (its prompt, reply schema, model, or settings) names in KEPT the postings it reads differently,
and every other posting keeps its earlier read. A legacy read without a reply can only carry its saved facts."""
import re
from typing import Any, NamedTuple

from . import ai_steps, description_facts, index_store, index_version, store
from .graph import FactStore
from .posting_facts import PostingFacts


class Kept(NamedTuple):
    """A compatible earlier step, except for postings whose title or description matches text."""
    step_digest: str
    text: re.Pattern | None = None


class Saved(NamedTuple):
    step_digest: str
    facts: PostingFacts
    reading_digest: str | None
    reading: dict | None


class Carried(NamedTuple):
    facts: PostingFacts
    reading_digest: str | None
    reading: dict | None


# Only detail replies predate the joint location reader. The Swedish terms changed which
# postings the detail step could recognize as requiring attendance.
SWEDISH_MODES = re.compile(
    r"\b(?:distans|distansarbete|fj[äa]rrarbete|arbeta hemifr[åa]n|jobba hemifr[åa]n|"
    r"hybridarbete|hybridmodell|p[åa] plats|p[åa] kontoret|p[åa] arbetsplatsen)\b", re.I)
KEPT = {
    description_facts.STEP: (
        Kept("407c99d631bcc8c9ed4db58a1349c84d1dcbcd181ae0e771051b4b35c2144db3", text=SWEDISH_MODES),
        Kept("ebc5e53fd31497de5a8cbd05e4029aee46f706eaf223d0d026736efb263246e3"),
        # The slim detail read (PR 554) dropped the duty, skill, language and primary-work groups and kept the other
        # questions. Its paired benchmark read the kept fields the same, so every earlier reading carries, cut to them.
        Kept("a1b4ac71257ce4aa9267f99a44bc65b4406306d7e91352d3662bdd5c62682450"),
        # Low reasoning effort (2026-12-13) read the same facts as the default within run-to-run spread, so every
        # earlier reading carries.
        Kept("49a88d5f4be630f9a39ac2556745b502877b59d9e540f96e7da0820eab2e3cf5"),
    ),
}


def lookup(step):
    """The step digests whose saved reads may carry, and the reading digest a saved reading must have to be grounded
    again as it is."""
    return [kept.step_digest for kept in KEPT.get(step, ())], ai_steps.reading_digests([step])[step]


def carried(step, saved: list[Saved], posting: dict[str, Any]) -> Carried | None:
    """The facts the step's current digest takes from an earlier saved read of this posting, or None to read it."""
    _, reading_digest = lookup(step)
    description = posting["description"]

    def carry_reply(row):
        # A reply change can drop fields, so the reading keeps only the ones the current reply asks for.
        fields = description_facts.READINGS[step].model_fields
        reading = {field: value for field, value in row.reading.items() if field in fields}
        reply = description_facts.saved_reading(step, reading, description)
        facts, _ = description_facts.ground(reply, description, description_facts.labels(posting))
        return Carried(facts, reading_digest, reading)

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
            # No later change reads this posting differently, so the reading is the current reply.
            return carry_reply(row)
        return Carried(row.facts, None, None)
    return None


# The earlier reads of the given read keys that the step's current digest may carry.
EARLIER = """FROM rolewatch_index.saved_facts
    WHERE read_digest=ANY(%(keys)s) AND step_digest<>%(step)s AND (step_digest=ANY(%(digests)s) OR reading_digest=%(reading)s)"""


def earlier(step, keys):
    digests, reading_digest = lookup(step)
    return {"keys": list(keys), "step": ai_steps.digests([step])[step], "digests": digests, "reading": reading_digest}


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
    step_digest = ai_steps.digests([step])[step]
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


# Find missing read keys before touching posting versions. Joining first makes PostgreSQL scan the open index
# and probe saved facts for each version, even when all or almost all earlier reads have already carried.
UNCARRIED = """
    WITH missing AS MATERIALIZED (
        SELECT prior.read_digest
        FROM (
            SELECT read_digest FROM rolewatch_index.saved_facts
            WHERE step_digest=ANY(%(digests)s) AND step_digest<>%(step)s
            UNION
            SELECT read_digest FROM rolewatch_index.saved_facts
            WHERE reading_digest=%(reading)s AND step_digest<>%(step)s
        ) prior
        WHERE NOT EXISTS (
            SELECT FROM rolewatch_index.saved_facts c
            WHERE c.step_digest=%(step)s AND c.read_digest=prior.read_digest
        )
    )
    SELECT missing.read_digest, active.opening_id, active.version
    FROM missing CROSS JOIN LATERAL (
        SELECT v.opening_id,v.version FROM rolewatch_index.posting_versions v
        JOIN rolewatch_index.openings o ON (o.id,o.current_version)=(v.opening_id,v.version) AND o.state='open'
        WHERE v.read_digest=missing.read_digest
        LIMIT 1
    ) active
"""


def uncarried(conn, step) -> dict[str, tuple]:
    """The open versions, by read key, whose earlier read of the step has not been carried to its current digest."""
    return {row["read_digest"]: (row["opening_id"], row["version"])
            for row in conn.execute(UNCARRIED, earlier(step, ()))}


def carry_versions(conn, step, refs: dict[str, tuple], *, save=True) -> dict[str, PostingFacts]:
    """Carry earlier reads to these index versions, keyed by read key. Only versions with an earlier read load their
    text."""
    candidates = {row["read_digest"]: refs[row["read_digest"]]
                  for row in conn.execute(f"SELECT DISTINCT read_digest {EARLIER}", earlier(step, refs))}
    if not candidates:
        return {}
    postings = index_store.postings_for_facts(conn, candidates.values(), active=True, board=step == description_facts.LOCATION_STEP)
    return carry(conn, step, {key: postings[ref] for key, ref in candidates.items()
                              if ref in postings and description_facts.read_key(postings[ref], step) == key}, save=save)

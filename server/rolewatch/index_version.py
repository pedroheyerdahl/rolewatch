"""The crawler's version identity, the board facts each version stores and how they are read, and the text shared
by posting embeddings."""
from hashlib import sha256

from pydantic import ValidationError

from .boards.facts import board_facts, board_inputs
from .content_hash import digest
from .posting_facts import PostingFacts

EMBEDDING_TEXT_CHARS = 2000
EMBEDDING_INPUT_BYTES = 8000
POSTING_TEXT = "{title}\n{description}"
INDEX_BOARD_VERSION = "index_board_version"
# Publisher fields that define an index version, beside the raw fields the board-facts mapping reads.
POSTING_VERSION_FIELDS = ("key", "title", "company", "url", "application_url", "description")
# The board-facts reader's output version. Change it only when the reader's output changes: the worker then re-saves
# the board facts of every version (millions of rewrites in version_board_facts over hours).
# Reads never wait for it: board_facts_of reads a version the refresh has not reached with the running reader.
# tests/unit/test_board_facts.py fails on any edit to the reader's files until its digest is updated, so each edit
# decides whether the output changed.
BOARD_FACTS_REVISION = "c61229252d5cebb830df5b21322e27e1448efac2aead51923a233d84fcbbb6aa"
# A version's saved board facts, if any, as `b`, beside `v`, its posting_versions row. A version without a row has
# no facts yet (a trimmed one never gets them).
BOARD_FACTS_JOIN = """LEFT JOIN rolewatch_index.version_board_facts b
    ON (b.version,b.opening_id)=(v.version,v.opening_id)"""
# A version's board facts as the running reader states them (see board_facts_of): the saved ones when this reader
# wrote them, else the version's posting and source kind to read them from. Needs BOARD_FACTS_JOIN.
_STALE_BOARD = "b.revision IS DISTINCT FROM %(board_revision)s"
BOARD_FACTS_COLUMNS = f"""CASE WHEN NOT ({_STALE_BOARD}) THEN b.facts END AS board_facts,
    CASE WHEN {_STALE_BOARD} THEN v.posting END AS board_posting,
    CASE WHEN {_STALE_BOARD} THEN (SELECT s.kind FROM rolewatch_index.sources s WHERE s.id=v.source_id) END AS board_kind"""
_SAVED_FACT_DEFAULTS = PostingFacts().model_dump(mode="json", exclude_computed_fields=True)


def posting_text(posting, chars):
    return POSTING_TEXT.format(title=posting["title"], description=(posting.get("description") or "")[:chars])


def embedding_input(text):
    return text.encode()[:EMBEDDING_INPUT_BYTES].decode(errors="ignore")


def embedding_key(posting):
    return sha256(embedding_input(posting_text(posting, EMBEDDING_TEXT_CHARS)).encode()).hexdigest()


def posting_version(kind, posting):
    # Display fields such as workplace and salary can change when an adapter interprets the same source fields.
    material = {key: posting.get(key) for key in POSTING_VERSION_FIELDS}
    return digest([material, board_inputs(kind, posting.get("raw"))])


def validate_facts(value):
    # A page of compact board and description facts omits most fields. Validate plain defaults
    # instead of deep-copying a model for every omitted field in every opening.
    return PostingFacts.model_validate(_SAVED_FACT_DEFAULTS | value if isinstance(value, dict) else value)


def saved_facts(value):
    """Saved facts that still fit the schema, or None for a value written before the schema changed."""
    try:
        return validate_facts(value)
    except ValidationError:
        return None


def board_facts_of(row):
    """The board facts of a row selected with BOARD_FACTS_COLUMNS. Board facts are code, so a reader change never
    leaves a version unread: until the refresh saves the new reader's facts, they are read here from the version."""
    if row["board_posting"] is None:
        return row["board_facts"]
    return read_board_facts(row["board_kind"], row["board_posting"])


def read_board_facts(kind, posting):
    facts = board_facts(kind, board_inputs(kind, posting.get("raw")), posting)
    return facts.model_dump(mode="json", exclude_defaults=True, exclude_computed_fields=True)

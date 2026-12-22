"""The crawler's version identity, the board facts each version stores and how they are read, and the text shared
by posting embeddings."""
from hashlib import sha256

from pydantic import ValidationError

from .boards.facts import board_facts, board_inputs
from .content_hash import code_revision, digest
from .posting_facts import PostingFacts

EMBEDDING_TEXT_CHARS = 2000
EMBEDDING_INPUT_BYTES = 8000
POSTING_TEXT = "{title}\n{description}"
INDEX_BOARD_VERSION = "index_board_version"
# Publisher fields that define an index version, beside the raw fields the board-facts mapping reads.
POSTING_VERSION_FIELDS = ("key", "title", "company", "url", "application_url", "description")
# The board-facts reader and every file it reads.
READER_FILES = ("boards/facts.py", "boards/common.py", "posting_facts.py", "text.py", "countries.py", "countries.json",
                "city_countries.json")
# An edit to the reader makes the worker read every version again and save the facts that changed
# (index_store.refresh_board_facts). Reads never wait for it: until it ends, board_facts_of uses the running reader.
BOARD_FACTS_REVISION = code_revision(*READER_FILES)
# A version's saved board facts, if any, as `b`, beside `v`, its posting_versions row. A version without a row has
# no facts yet (a trimmed one never gets them).
BOARD_FACTS_JOIN = """LEFT JOIN rolewatch_index.version_board_facts b
    ON (b.version,b.opening_id)=(v.version,v.opening_id)"""
# A version's board facts as the running reader states them (see board_facts_of): the saved ones once the refresh has
# checked them all against this reader, else the version's posting and source kind to read them from. Needs
# BOARD_FACTS_JOIN.
_STALE_BOARD = """(b.version IS NULL OR NOT EXISTS (
        SELECT FROM rolewatch_index.board_facts_reader WHERE settled AND revision=%(board_revision)s))"""
BOARD_FACTS_COLUMNS = f"""CASE WHEN NOT {_STALE_BOARD} THEN b.facts END AS board_facts,
    CASE WHEN {_STALE_BOARD} THEN v.posting END AS board_posting,
    CASE WHEN {_STALE_BOARD} THEN (SELECT s.kind FROM rolewatch_index.sources s WHERE s.id=v.source_id) END AS board_kind"""


def version_by_digest(columns, version):
    return f"""SELECT {columns} FROM rolewatch_index.version_board_facts b
        JOIN rolewatch_index.posting_versions v USING (version,opening_id) WHERE b.version={version}"""


def workspace_version(columns, version, key):
    """A query for `columns` of the index version a workspace posting names by `version` and `key` (SQL expressions),
    as `v` with its saved board facts `b`: the key's opening finds the version's row by primary key, and a version
    moved to another opening by a merge, or whose key the board no longer lists, by the version alone. A posting
    saved without a version, or whose version is gone, reads the version the key now shows, as `board_version`
    NULL."""
    return f"""SELECT * FROM (
        SELECT {columns}, 0 AS rank, v.version AS board_version
        FROM rolewatch_index.posting_presence p
        JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(p.opening_id,{version})
        {BOARD_FACTS_JOIN}
        WHERE p.posting_key={key}
        UNION ALL
        {version_by_digest(f"{columns}, 1, v.version", version)}
        UNION ALL
        SELECT {columns}, 2, NULL FROM rolewatch_index.posting_presence p
        JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(p.opening_id,p.version)
        {BOARD_FACTS_JOIN}
        WHERE p.posting_key={key}) found
    ORDER BY rank LIMIT 1"""


def current_listing(columns, key, preferred):
    """Resolve a native posting key to a live source version, preferring the version already in use."""
    return f"""SELECT {columns}
        FROM rolewatch_index.posting_presence p
        JOIN rolewatch_index.posting_versions v ON (v.opening_id,v.version)=(p.opening_id,p.version)
        WHERE p.posting_key={key} AND p.present
        ORDER BY (p.version={preferred}) DESC NULLS LAST, p.source_id
        LIMIT 1"""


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

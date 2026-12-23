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
# (index_store.refresh_board_facts). Until that reaches a version, everything uses the facts saved for it.
BOARD_FACTS_REVISION = code_revision(*READER_FILES)
# A version's digest as every posting outside the index names it. The index's own rows point at `posting_versions.id`.
VERSION = "encode(v.version,'hex')"


def version_by_digest(columns, version):
    return f"SELECT {columns} FROM rolewatch_index.posting_versions v WHERE v.version=decode({version},'hex')"


def workspace_version(columns, version, key):
    """A query for `columns` of the index version a workspace posting names by `version` and `key` (SQL expressions),
    as `v`: the one the key's opening holds, and a version moved to another opening by a merge, or whose key the board
    no longer lists, by the version alone. A posting saved without a version, or whose version is gone, reads the
    version the key now shows, as `board_version` NULL."""
    return f"""SELECT * FROM (
        SELECT {columns}, 0 AS rank, {VERSION} AS board_version
        FROM rolewatch_index.posting_presence p
        JOIN rolewatch_index.posting_versions v ON (v.version,v.opening_id)=(decode({version},'hex'),p.opening_id)
        WHERE p.posting_key={key}
        UNION ALL
        {version_by_digest(f"{columns}, 1, {VERSION}", version)}
        UNION ALL
        SELECT {columns}, 2, NULL FROM rolewatch_index.posting_presence p
        JOIN rolewatch_index.posting_versions v ON v.id=p.version_id
        WHERE p.posting_key={key}) found
    ORDER BY rank LIMIT 1"""


def current_listing(key, preferred):
    """The live source version a native posting key resolves to, preferring the version already in use."""
    return f"""SELECT {VERSION} AS version
        FROM rolewatch_index.posting_presence p
        JOIN rolewatch_index.posting_versions v ON v.id=p.version_id
        WHERE p.posting_key={key} AND p.present
        ORDER BY (v.version=decode({preferred},'hex')) DESC NULLS LAST, p.source_id
        LIMIT 1"""


_SAVED_FACT_DEFAULTS = PostingFacts().model_dump(mode="json", exclude_computed_fields=True)


def posting_text(posting, chars):
    return POSTING_TEXT.format(title=posting["title"], description=(posting.get("description") or "")[:chars])


def embedding_input(text):
    return text.encode()[:EMBEDDING_INPUT_BYTES].decode(errors="ignore")


def embedding_key(posting):
    return sha256(embedding_input(posting_text(posting, EMBEDDING_TEXT_CHARS)).encode()).hexdigest()


def posting_version(kind, posting):
    # The pay words a card shows can change when an adapter interprets the same source fields.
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


def read_board_facts(kind, posting):
    facts = board_facts(kind, board_inputs(kind, posting.get("raw")), posting)
    return facts.model_dump(mode="json", exclude_defaults=True, exclude_computed_fields=True)

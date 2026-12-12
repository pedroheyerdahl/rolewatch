"""The crawler's version identity, the board facts each version stores and how they are read, and the text shared
by posting embeddings."""
from hashlib import sha256
from pathlib import Path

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
# The board-facts reader and everything it reads. Any edit to these files, comments included, changes the revision,
# and the worker then re-saves the board facts of every open opening (free, but it takes hours). Reads never wait for
# it: board_facts_of reads a version the refresh has not reached with the running reader.
_FACT_READER_FILES = ("boards/facts.py", "boards/common.py", "posting_facts.py", "countries.py", "countries.json",
                      "city_countries.json")
BOARD_FACTS_REVISION = sha256(b"".join(sha256((Path(__file__).parent / path).read_bytes()).digest()
                                      for path in _FACT_READER_FILES)).hexdigest()
# A version's board facts as the running reader states them (see board_facts_of): the saved ones when this reader
# wrote them, else the version's posting and source kind to read them from. Reads `v`, a posting_versions row.
_STALE_BOARD = "v.board_facts_revision IS DISTINCT FROM %(board_revision)s"
BOARD_FACTS_COLUMNS = f"""CASE WHEN NOT ({_STALE_BOARD}) THEN v.board_facts END AS board_facts,
    CASE WHEN {_STALE_BOARD} THEN v.posting END AS board_posting,
    CASE WHEN {_STALE_BOARD} THEN (SELECT s.kind FROM rolewatch_index.sources s WHERE s.id=v.source_id) END AS board_kind"""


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


def saved_facts(value):
    """Saved facts that still fit the schema, or None for a value written before the schema changed."""
    try:
        return PostingFacts.model_validate(value)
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

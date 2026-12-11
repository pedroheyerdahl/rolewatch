"""The crawler's version identity, the board facts each version stores and how they are read, and the text shared
by posting embeddings."""
from hashlib import sha256
from pathlib import Path

from pydantic import ValidationError

from .boards.facts import board_facts, board_inputs
from .posting_facts import BOARD_FIELDS, PostingFacts, unread_facts

EMBEDDING_TEXT_CHARS = 2000
EMBEDDING_INPUT_BYTES = 8000
POSTING_TEXT = "{title}\n{description}"
INDEX_BOARD_VERSION = "index_board_version"
# Publisher fields that define an index version, beside the raw fields the board-facts mapping reads.
POSTING_VERSION_FIELDS = ("key", "title", "company", "url", "application_url", "description")
# The board-facts reader and everything it reads. Any edit to these files, comments included, changes the revision,
# and the worker then re-derives the board facts of every open opening (free, but it takes hours).
_FACT_READER_FILES = ("boards/facts.py", "boards/common.py", "posting_facts.py", "countries.py", "countries.json",
                      "places.py", "places.json")
BOARD_FACTS_REVISION = sha256(b"".join(sha256((Path(__file__).parent / path).read_bytes()).digest()
                                      for path in _FACT_READER_FILES)).hexdigest()
CURRENT_BOARD_REVISION = "v.board_facts_revision=%(board_revision)s"
CURRENT_BOARD_FACTS = f"CASE WHEN {CURRENT_BOARD_REVISION} THEN v.board_facts END"
UNREAD_BOARD_FACTS = unread_facts(BOARD_FIELDS, "deferred")


def posting_text(posting, chars):
    return POSTING_TEXT.format(title=posting["title"], description=(posting.get("description") or "")[:chars])


def embedding_input(text):
    return text.encode()[:EMBEDDING_INPUT_BYTES].decode(errors="ignore")


def embedding_key(posting):
    return sha256(embedding_input(posting_text(posting, EMBEDDING_TEXT_CHARS)).encode()).hexdigest()


def posting_version(kind, posting):
    from .store import digest

    # Display fields such as workplace and salary can change when an adapter interprets the same source fields.
    material = {key: posting.get(key) for key in POSTING_VERSION_FIELDS}
    return digest([material, board_inputs(kind, posting.get("raw"))])


def saved_facts(value):
    """Saved facts that still fit the schema, or None for a value written before the schema changed."""
    try:
        return PostingFacts.model_validate(value)
    except ValidationError:
        return None


def read_board_facts(kind, posting):
    facts = board_facts(kind, board_inputs(kind, posting.get("raw")), posting)
    return facts.model_dump(mode="json", exclude_defaults=True, exclude_computed_fields=True)

"""The crawler's version identity, the board facts each version stores and how they are read, and the text shared
by posting embeddings."""
from hashlib import sha256
from pathlib import Path

from .boards.fact_inputs import POSTING_VERSION_FIELDS, board_inputs
from .boards.facts import MAPPINGS, board_facts
from pydantic import ValidationError

from .posting_facts import Fact, PostingFacts

EMBEDDING_TEXT_CHARS = 2000
EMBEDDING_INPUT_BYTES = 8000
POSTING_TEXT = "{title}\n{description}"
INDEX_BOARD_VERSION = "index_board_version"
# Changes to the reader, its inputs or its country data invalidate cached interpretations immediately.
_FACT_READER_FILES = ("boards/facts.py", "boards/fact_inputs.py", "boards/common.py", "boards/bamboohr.py",
                      "boards/feeds.py", "boards/forem.py", "boards/pinpoint.py", "boards/workday.py",
                      "posting_facts.py", "criteria.py", "countries.py", "countries.json", "city_countries.json")
BOARD_FACTS_REVISION = sha256(b"".join(sha256((Path(__file__).parent / path).read_bytes()).digest()
                                      for path in _FACT_READER_FILES)).hexdigest()
CURRENT_BOARD_REVISION = "v.board_facts_revision=%(board_revision)s"
CURRENT_BOARD_FACTS = f"CASE WHEN {CURRENT_BOARD_REVISION} THEN v.board_facts END"
UNREAD_BOARD_FACTS = PostingFacts(**{
    field: Fact(unread_cause="deferred")
    for field in ("employer", "language", "employment_types", "pay", "work_options")
})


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
    facts = board_facts(kind if kind in MAPPINGS else "web", board_inputs(kind, posting.get("raw")), posting)
    return facts.model_dump(mode="json", exclude_defaults=True, exclude_computed_fields=True)

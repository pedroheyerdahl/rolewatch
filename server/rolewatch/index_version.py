"""The crawler's version identity and the text shared by posting embeddings."""
from hashlib import sha256

from .boards.facts import MAPPINGS, board_facts
from .posting_facts import Fact, PostingFacts

EMBEDDING_TEXT_CHARS = 2000
EMBEDDING_INPUT_BYTES = 8000
POSTING_TEXT = "{title}\n{description}"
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


def version_and_facts(kind, posting):
    from .store import digest

    facts = board_facts(kind if kind in MAPPINGS else "web", posting.get("raw"), posting)
    material = facts.model_dump(mode="json", exclude_defaults=True, exclude_computed_fields=True)
    # The board claims capture material raw fields without making markup and fetch metadata versioned inputs.
    return digest([{key: value for key, value in posting.items() if key != "raw"}, material]), material

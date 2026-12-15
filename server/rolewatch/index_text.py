"""Posting descriptions, each stored once in `rolewatch_index.texts`, keyed by the SHA-256 of the text alone.

A version names its text by `posting_versions.description_digest`, so versions, openings and sources that repeat a
description share one row. Bodies are zstd frames compressed with a dictionary trained on descriptions (about 28% of
the text on production postings, against about 59% with PostgreSQL's own compression). PostgreSQL cannot read them, so
code that needs a description selects the body with its version (TEXT_JOIN) and decodes it here. A frame names the dictionary it used, so
a newer dictionary never makes older bodies unreadable."""
from hashlib import sha256

import zstandard

# Postings longer than this are cut where they enter the index and a workspace, so every reader of a posting reads
# the same text.
MAX_DESCRIPTION_CHARS = 60_000
LEVEL = 9
DICTIONARY_BYTES = 1 << 20
# zstd needs enough distinct samples to train a dictionary that helps; below this the bodies go without one.
TRAINING_MIN = 2000
TRAINING_SAMPLES = 20000
_dictionaries: dict[int, zstandard.ZstdCompressionDict] = {}


def digest(text: str) -> bytes:
    return sha256(text.encode()).digest()


def add_dictionary(dictionary_id, body):
    """Remember a dictionary read some other way, as an evaluation reading production through the SQL gateway."""
    dictionary = zstandard.ZstdCompressionDict(bytes(body))
    # Prepared once: unprepared, each new compressor digests the whole dictionary again (about 7 ms per text).
    dictionary.precompute_compress(level=LEVEL)
    _dictionaries[dictionary_id] = dictionary


def _dictionary(conn, dictionary_id):
    if dictionary_id not in _dictionaries:
        row = conn.execute("SELECT body FROM rolewatch_index.text_dictionaries WHERE id=%s", (dictionary_id,)).fetchone()
        if row is None:
            raise LookupError(f"Text dictionary {dictionary_id} is missing.")
        add_dictionary(dictionary_id, row["body"])
    return _dictionaries[dictionary_id]


def compressor(conn):
    """A compressor with the newest dictionary, or none on a database that has too few texts to train one."""
    row = conn.execute("SELECT id FROM rolewatch_index.text_dictionaries ORDER BY trained_at DESC LIMIT 1").fetchone()
    if row is None:
        return zstandard.ZstdCompressor(level=LEVEL)
    return zstandard.ZstdCompressor(level=LEVEL, dict_data=_dictionary(conn, row["id"]))


def decode(conn, body) -> str:
    dictionary_id = zstandard.get_frame_parameters(body).dict_id
    decompressor = zstandard.ZstdDecompressor(dict_data=_dictionary(conn, dictionary_id)) if dictionary_id \
        else zstandard.ZstdDecompressor()
    return decompressor.decompress(body).decode()


def save(conn, texts) -> list[bytes]:
    """Store the texts not stored yet and return each one's digest, in order."""
    digests = [digest(text) for text in texts]
    # The lock keeps retention (index_retention._drop_texts) from deleting a reused text before this transaction
    # points a version at it.
    stored = {bytes(row["digest"]) for row in conn.execute(
        "SELECT digest FROM rolewatch_index.texts WHERE digest=ANY(%s) FOR KEY SHARE", (list(set(digests)),))}
    new = {key: text for key, text in zip(digests, texts, strict=True) if key not in stored}
    if new:
        compress = compressor(conn).compress
        # Concurrent writers of one text insert it in key order and keep whichever body came first.
        conn.cursor().executemany(
            "INSERT INTO rolewatch_index.texts (digest,body) VALUES (%s,%s) ON CONFLICT DO NOTHING",
            [(key, compress(text.encode())) for key, text in sorted(new.items())])
    return digests


# Join to a query over posting_versions `v` and select `vt.body AS description_body`, so each version's text comes
# from the same snapshot as the version: retention may point a version at an excerpt and delete its old text between
# two statements (index_retention).
TEXT_JOIN = "LEFT JOIN rolewatch_index.texts vt ON vt.digest=v.description_digest"


def body_of(digest):
    """SQL for the body of the text a workspace row names by `digest`, a column of its query."""
    return f"(SELECT t.body FROM rolewatch_index.texts t WHERE t.digest={digest})"


def describe(conn, rows, key="posting"):
    """Fill each row's posting with its description, decoded from the row's `description_body` (TEXT_JOIN). A trimmed
    record names no text and keeps none."""
    rows = list(rows)
    for row in rows:
        if (body := row.pop("description_body")) is not None:
            row[key] = {**row[key], "description": decode(conn, bytes(body))}
    return rows


def train(conn, samples) -> int | None:
    """Train and save a dictionary from sample descriptions. Returns its ID, or None with too few samples."""
    samples = [text.encode() for text in samples if text]
    if len(samples) < TRAINING_MIN:
        return None
    dictionary = zstandard.train_dictionary(DICTIONARY_BYTES, samples, level=LEVEL)
    conn.execute("INSERT INTO rolewatch_index.text_dictionaries (id,body) VALUES (%s,%s)",
                 (dictionary.dict_id(), dictionary.as_bytes()))
    return dictionary.dict_id()

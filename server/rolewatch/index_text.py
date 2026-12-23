"""The index's compressed columns: posting descriptions, each stored once in `rolewatch_index.texts` and keyed by the
SHA-256 of the text alone, and the posting fields and board facts of each version.

A version names its text by `posting_versions.description_digest`, so versions, openings and sources that repeat a
description share one row. Bodies are zstd frames compressed with a dictionary trained on descriptions (about 28% of
the text on production postings, against about 59% with PostgreSQL's own compression). PostgreSQL cannot read them, so
code that needs a description selects the body with its version (TEXT_JOIN) and decodes it here. A frame names the dictionary it used, so
a newer dictionary never makes older bodies unreadable.

`posting_versions.posting` and `.facts` are JSON in the same frames, each with a dictionary of its own kind: about 180
and 75 bytes a version, against 1,400 and 600 as jsonb. No query can look inside them, so what SQL filters or joins on
is a column."""
import json
import threading
from hashlib import sha256

import zstandard

# Postings longer than this are cut where they enter the index and a workspace, so every reader of a posting reads
# the same text.
MAX_DESCRIPTION_CHARS = 60_000
LEVEL = 9
DESCRIPTION, POSTING, FACTS = "description", "posting", "facts"
DICTIONARY_BYTES = {DESCRIPTION: 1 << 20, POSTING: 110 << 10, FACTS: 110 << 10}
# zstd needs enough distinct samples to train a dictionary that helps; below this the bodies go without one.
TRAINING_MIN = 2000
_dictionaries: dict[int, zstandard.ZstdCompressionDict] = {}
# Each thread's decompressors by dictionary: threads can't share one, and a new one takes 20 times as long as its text.
_decompressors = threading.local()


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


def compressor(conn, kind=DESCRIPTION):
    """A compressor with the kind's newest dictionary, or none on a database that has too few samples to train one."""
    row = conn.execute("""SELECT id FROM rolewatch_index.text_dictionaries WHERE kind=%s
                          ORDER BY trained_at DESC LIMIT 1""", (kind,)).fetchone()
    if row is None:
        return zstandard.ZstdCompressor(level=LEVEL)
    return zstandard.ZstdCompressor(level=LEVEL, dict_data=_dictionary(conn, row["id"]))


def decode_all(conn, bodies) -> list[str]:
    """Each body's text, in order. The bodies of one dictionary are decompressed in one call: every call lets the
    process's other threads run, and in a busy worker the thread then waits up to 5 ms for each of them before it goes
    on, so a call per body made a batch of a thousand postings take minutes."""
    texts, frames = [""] * len(bodies), {}
    for index, body in enumerate(bodies):
        # zstandard's batch call corrupts memory when it has nothing to write, so an empty text never reaches it.
        if zstandard.frame_content_size(body):
            frames.setdefault(zstandard.get_frame_parameters(body).dict_id, []).append(index)
    ready = _decompressors.__dict__.setdefault("ready", {})
    for dictionary_id, indexes in frames.items():
        if dictionary_id not in ready:
            ready[dictionary_id] = zstandard.ZstdDecompressor(
                dict_data=_dictionary(conn, dictionary_id) if dictionary_id else None)
        decoded = ready[dictionary_id].multi_decompress_to_buffer([bodies[index] for index in indexes])
        for index, text in zip(indexes, decoded, strict=True):
            texts[index] = text.tobytes().decode()
    return texts


def decode(conn, body) -> str:
    return decode_all(conn, [body])[0]


def _jsonb_order(value):
    """The key order jsonb prints, which the dictionaries were trained on: in another order a posting
    takes a sixth more, and board facts half as much again."""
    if isinstance(value, dict):
        return {key: _jsonb_order(value[key]) for key in sorted(value, key=lambda key: (len(key.encode()), key.encode()))}
    return [_jsonb_order(item) for item in value] if isinstance(value, list) else value


def pack(conn, kind, value) -> bytes:
    return compressor(conn, kind).compress(json.dumps(_jsonb_order(value), ensure_ascii=False).encode())


def unpack(conn, body):
    return json.loads(decode(conn, body))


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


def describe(conn, rows):
    """Decode each row's packed `posting` and `board_facts`, and fill its posting with the description decoded from
    `description_body` (TEXT_JOIN). A trimmed record names no text and keeps none."""
    rows = list(rows)
    packed = [(row, column) for row in rows for column in ("posting", "board_facts", "description_body")
              if isinstance(row.get(column), bytes)]
    for (row, column), text in zip(packed, decode_all(conn, [row[column] for row, column in packed]), strict=True):
        row[column] = text if column == "description_body" else json.loads(text)
    for row in rows:
        if (description := row.pop("description_body", None)) is not None:
            row["posting"] = {**row.get("posting", {}), "description": description}
    return rows


def train(conn, samples, kind=DESCRIPTION) -> int | None:
    """Train and save a dictionary from sample texts. Returns its ID, or None with too few samples."""
    samples = [text.encode() for text in samples if text]
    if len(samples) < TRAINING_MIN:
        return None
    dictionary = zstandard.train_dictionary(DICTIONARY_BYTES[kind], samples, level=LEVEL)
    conn.execute("INSERT INTO rolewatch_index.text_dictionaries (id,kind,body) VALUES (%s,%s,%s)",
                 (dictionary.dict_id(), kind, dictionary.as_bytes()))
    return dictionary.dict_id()

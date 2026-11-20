"""Hybrid rank fusion over approved profile evidence."""
import hashlib
import math
import os
import re
from collections import Counter
from functools import lru_cache

DIMENSIONS = 256


def local_embedding(text: str) -> list[float]:
    """A reproducible hashed token vector for a key-free demo."""
    values = [0.0] * DIMENSIONS
    for word, frequency in Counter(re.findall(r"[\w+#]+", text.casefold())).items():
        digest = hashlib.blake2b(word.encode(), digest_size=8).digest()
        index = int.from_bytes(digest[:4], "big") % DIMENSIONS
        values[index] += (1 if digest[4] % 2 else -1) * (1 + math.log(frequency))
    norm = math.sqrt(sum(value * value for value in values)) or 1.0
    return [value / norm for value in values]


@lru_cache(maxsize=1)
def provider_embeddings():
    from langchain_openai import OpenAIEmbeddings

    return OpenAIEmbeddings(
        model=os.environ["ROLEWATCH_EMBEDDING_MODEL"], dimensions=DIMENSIONS,
        max_retries=0, request_timeout=25,
    )


def embedding_mode(mode: str) -> str:
    return os.getenv("ROLEWATCH_EMBEDDING_MODEL", "") if mode == "model" else ""


def embed(text: str, mode: str) -> list[float]:
    if embedding_mode(mode):
        return provider_embeddings().embed_query(text[:12000])
    return local_embedding(text)


def vector(values: list[float]) -> str:
    return "[" + ",".join(str(value) for value in values) + "]"


def index_facts(conn, namespace: str, facts: list[dict], mode: str):
    indexed = conn.execute(
        "SELECT fact_id FROM experience_index WHERE namespace = %s", (namespace,),
    ).fetchall()
    existing = {row["fact_id"] for row in indexed}
    missing = [fact for fact in facts if fact["id"] not in existing]
    if not missing:
        return
    provider = embedding_mode(mode) or "local-hash-v1"
    texts = {hashlib.sha256(fact["text"].encode()).hexdigest(): fact["text"] for fact in missing}
    cached = {row["fingerprint"]: row["embedding"] for row in conn.execute(
        """SELECT fingerprint,embedding::text AS embedding FROM experience_vectors
           WHERE provider=%s AND fingerprint=ANY(%s)""", (provider, list(texts)),
    )}
    uncached = [key for key in texts if key not in cached]
    if uncached:
        new_texts = [texts[key] for key in uncached]
        vectors = (provider_embeddings().embed_documents(new_texts) if embedding_mode(mode)
                   else [local_embedding(text) for text in new_texts])
        for key, values in zip(uncached, vectors, strict=True):
            cached[key] = vector(values)
            conn.execute(
                """INSERT INTO experience_vectors (provider,fingerprint,embedding)
                   VALUES (%s,%s,%s::vector) ON CONFLICT DO NOTHING""", (provider, key, cached[key]),
            )
    for fact in missing:
        key = hashlib.sha256(fact["text"].encode()).hexdigest()
        conn.execute(
            """INSERT INTO experience_index (namespace, fact_id, content, embedding)
               VALUES (%s, %s, %s, %s::vector) ON CONFLICT DO NOTHING""",
            (namespace, fact["id"], fact["text"], cached[key]),
        )


def retrieve(conn, namespace: str, facts: list[dict], query: str, mode: str) -> list[dict]:
    if not facts:
        return []
    index_facts(conn, namespace, facts, mode)
    lexical = conn.execute(
        """SELECT fact_id, content FROM experience_index
           WHERE namespace = %s AND search @@ websearch_to_tsquery('english', %s)
           ORDER BY ts_rank_cd(search, websearch_to_tsquery('english', %s)) DESC, fact_id LIMIT 8""",
        (namespace, " OR ".join(sorted(set(re.findall(r"[a-zA-Z]{4,}", query.casefold())))[:60]),
         " OR ".join(sorted(set(re.findall(r"[a-zA-Z]{4,}", query.casefold())))[:60])),
    ).fetchall()
    semantic = conn.execute(
        """SELECT fact_id, content FROM experience_index WHERE namespace = %s
           ORDER BY embedding <=> %s::vector, fact_id LIMIT 8""",
        (namespace, vector(embed(query, mode))),
    ).fetchall()
    scores: Counter = Counter()
    content = {}
    for results in (lexical, semantic):
        for rank, row in enumerate(results, 1):
            scores[row["fact_id"]] += 1 / (60 + rank)
            content[row["fact_id"]] = row["content"]
    return [{"id": fact_id, "text": content[fact_id]} for fact_id, _ in scores.most_common(5)]

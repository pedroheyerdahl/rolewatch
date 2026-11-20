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


def vector(values: list[float]) -> str:
    return "[" + ",".join(str(value) for value in values) + "]"


def retrieve(conn, facts: list[dict], query: str, mode: str) -> list[dict]:
    """Return the five facts most relevant to the query, embedding each distinct text once per provider."""
    if not facts:
        return []
    provider = embedding_mode(mode) or "local-hash-v1"
    embed = provider_embeddings().embed_documents if embedding_mode(mode) else (
        lambda texts: [local_embedding(text) for text in texts])
    by_print = {hashlib.sha256(fact["text"].encode()).hexdigest(): fact for fact in facts}
    prints = list(by_print)
    stored = {row["fingerprint"] for row in conn.execute(
        "SELECT fingerprint FROM experience WHERE provider=%s AND fingerprint=ANY(%s)", (provider, prints))}
    missing = [key for key in prints if key not in stored]
    if missing:
        texts = [by_print[key]["text"] for key in missing]
        for key, text, values in zip(missing, texts, embed(texts), strict=True):
            conn.execute(
                """INSERT INTO experience(provider,fingerprint,content,embedding)
                   VALUES (%s,%s,%s,%s::vector) ON CONFLICT DO NOTHING""", (provider, key, text, vector(values)))
    words = " OR ".join(sorted(set(re.findall(r"[a-zA-Z]{4,}", query.casefold())))[:60])
    scope = "FROM experience, websearch_to_tsquery('english', %s) words WHERE provider=%s AND fingerprint=ANY(%s)"
    lexical = conn.execute(
        f"SELECT fingerprint {scope} AND search @@ words ORDER BY ts_rank_cd(search, words) DESC, fingerprint LIMIT 8",
        (words, provider, prints)).fetchall()
    semantic = conn.execute(
        f"SELECT fingerprint {scope} ORDER BY embedding <=> %s::vector, fingerprint LIMIT 8",
        (words, provider, prints, vector(embed([query[:12000]])[0]))).fetchall()
    scores: Counter = Counter()
    for results in (lexical, semantic):
        for rank, row in enumerate(results, 1):
            scores[row["fingerprint"]] += 1 / (60 + rank)
    return [by_print[key] for key, _ in scores.most_common(5)]

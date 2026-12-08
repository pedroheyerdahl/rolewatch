"""Check that a board claim quotes the payload fields its ref names."""
import json
import re


def text_at(payload, ref):
    value = payload
    for key, index in re.findall(r"([^.\[\]]+)|\[(\d+)\]", ref):
        value = value[key] if key else value[int(index)]
    return value if isinstance(value, str) else json.dumps(value)


def quotes_cited_fields(claim, text_of):
    """A claim built from several fields names each in its ref and quotes each, in the same order."""
    refs, quotes = claim["ref"].split(", "), claim["quote"].split("\n")
    return len(refs) == len(quotes) and all(quote in text_of(ref) for ref, quote in zip(refs, quotes))

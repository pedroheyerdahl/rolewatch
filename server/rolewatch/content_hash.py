"""Stable hashes for JSON content used in stored keys and versions."""
import hashlib
import json


def digest(data) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

from rolewatch.content_hash import digest


def test_digest_preserves_stored_json_keys():
    data = {"nested": [{"z": "ação", "b": None}, 42], "a": True}
    assert digest(data) == "261f9239dfde033a4030c4aeaf82fb35998e41eb64c671f44b7891953d2b4485"

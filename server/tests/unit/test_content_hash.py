from rolewatch import content_hash
from rolewatch.content_hash import digest


def test_digest_preserves_stored_json_keys():
    data = {"nested": [{"z": "ação", "b": None}, 42], "a": True}
    assert digest(data) == "261f9239dfde033a4030c4aeaf82fb35998e41eb64c671f44b7891953d2b4485"


def test_code_revision_follows_what_the_code_does(tmp_path, monkeypatch):
    monkeypatch.setattr(content_hash, "__file__", str(tmp_path / "content_hash.py"))

    def revision(text):
        (tmp_path / "rules.py").write_text(text)
        return content_hash.code_revision("rules.py")

    first = revision("def rule(a):\n    return a + 1\n")
    assert first == revision('"""Rules."""\n# Adds one.\ndef rule(a):\n    """Add one."""\n\n    return (a + 1)\n')
    assert first != revision("def rule(a):\n    return a + 2\n")

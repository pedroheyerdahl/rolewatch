import json
from contextlib import nullcontext

import import_sources


def test_import_sources_posts_supported_boards_only(tmp_path, monkeypatch, capsys):
    path = tmp_path / "feeds.json"
    board = {"name": "Example", "kind": "lever", "url": "https://api.lever.co/v0/postings/example"}
    path.write_text(json.dumps({"feeds": [board, {"name": "Other", "kind": "rss"}]}))
    monkeypatch.setattr("sys.argv", ["import_sources", str(path), "--api", "http://example.test"])
    sent = []

    def open_request(request, *, timeout):
        sent.append((request.get_method(), request.full_url, json.loads(request.data)))
        return nullcontext()

    monkeypatch.setattr(import_sources, "urlopen", open_request)
    import_sources.main()

    assert sent == [("POST", "http://example.test/api/sources", board)]
    assert json.loads(capsys.readouterr().out) == {"imported_or_updated": 1, "unsupported": 1, "failures": []}

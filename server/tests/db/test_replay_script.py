import json
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from urllib.error import HTTPError

from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

import replay
from rolewatch import api, graph, store, worker
from rolewatch.demo import DEMO_LABELS

def test_replay_screens_the_demo_and_preserves_applications(disposable_database, monkeypatch, capsys):
    store.initialize()
    client = TestClient(api.app)
    screening = graph.build_graph(InMemorySaver())
    monkeypatch.setenv("ROLEWATCH_ENABLE_REPLAY", "1")
    monkeypatch.setattr("sys.argv", ["replay"])

    with ThreadPoolExecutor(max_workers=1) as pool:
        def open_request(request, *, timeout):
            response = client.request(request.get_method(), request.full_url,
                                      content=request.data, headers=dict(request.header_items()))
            if response.is_error:
                raise HTTPError(request.full_url, response.status_code, response.reason_phrase, {}, None)
            if request.get_method() == "POST":
                while worker.work_once(pool, screening):
                    pass
            return BytesIO(response.content)

        monkeypatch.setattr(replay, "urlopen", open_request)
        replay.main()

    output = capsys.readouterr().out
    summary = json.loads(output[output.rfind("{\n"):])
    assert summary["labels_matched"] == len(DEMO_LABELS)
    assert summary["replay_new_versions"] == 0
    assert summary["application_preserved"]

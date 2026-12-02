from rolewatch.baseline import replay_summary


def test_replay_summary_compares_same_labeled_items():
    rows = [
        {"label": "consider", "original_queue": "excluded", "current": "strong"},
        {"label": "consider", "original_queue": "inbox", "current": "needs_review"},
        {"label": "consider", "original_queue": "excluded", "current": "unavailable"},
        {"label": "skip", "original_queue": "excluded", "current": "excluded"},
    ]
    summary = replay_summary(rows)
    assert summary["labeled_consider"] == 3
    assert summary["comparable_consider"] == 2
    assert summary["original_screened_out"] == 1
    assert summary["current_screened_out"] == 0
    assert summary["unavailable_consider"] == 1
    assert summary["good_roles_recovered"] == 1
    assert summary["good_roles_lost"] == 0


def test_replay_applies_current_rules_to_frozen_ats_fields(monkeypatch):
    from rolewatch.baseline import replay
    from rolewatch import collector, graph

    source = {"kind": "ashby", "name": "Employer", "url": "https://api.ashbyhq.com/posting-api/job-board/example"}
    raw = {"id": 1, "title": "Engineer", "descriptionPlain": "Build data pipelines.",
           "jobUrl": "https://jobs.ashbyhq.com/example/1",
           "location": "Toronto", "workplaceType": "OnSite"}
    previous = {**collector._normalize(source, raw), "workplace": "remote", "location_scope": "brazil"}
    envelope = {"baseline_source": source, "baseline_raw": raw, "posting": previous,
                "profile": {"facts": [], "languages": []}}
    monkeypatch.setenv("ROLEWATCH_MODEL", "mock")
    monkeypatch.setattr(graph, "evaluate", lambda *args: (_ for _ in ()).throw(AssertionError("Expected a location gate")))
    frozen, saved = replay([
        {"stratum": "inbox", "label": "consider", "version": "sample", "input": envelope},
        {"stratum": "inbox", "label": "consider", "version": "snapshot",
         "input": {"posting": previous, "profile": envelope["profile"]}},
    ])
    assert (frozen["current"], frozen["input_source"]) == ("needs_review", "frozen ATS fields")
    assert (saved["current"], saved["input_source"]) == ("needs_review", "saved normalized posting")
    assert previous["location_scope"] == "brazil"

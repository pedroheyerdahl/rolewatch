from rolewatch import closure_audit


def test_closed_postings_use_their_index_state_regardless_of_sample_name(monkeypatch):
    monkeypatch.setattr(closure_audit, "index_state", lambda conn: {})
    rows = [{"sample": "recent", "kind": "smartrecruiters", "bucket": bucket, "held_open": False,
             "live": live, "moved": moved, "opening_id": i, "posting_key": str(i), "url": f"https://example.org/{i}"}
            for i, (bucket, live, moved) in enumerate([
                ("read", True, False), ("read", True, True), ("unanswered", None, False),
            ])]

    card = closure_audit.scorecard(None, rows)

    assert card["cells"]["recent/all"] == {"checked": 3, "live": 2, "moved": 1, "gone": 0,
                                            "unknown": 1, "wrong_share": 0.5}
    assert card["cells"]["recent/smartrecruiters/read"]["wrong_share"] == 0.5
    assert card["cells"]["recent/smartrecruiters/unanswered"]["wrong_share"] is None
    assert [miss["opening_id"] for miss in card["misses"]] == [0]

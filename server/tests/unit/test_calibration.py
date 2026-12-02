from rolewatch.calibration import employer_fold, fit, pair_credit, score, validate


def test_history_weights_and_employer_holdout():
    rows = [{"company": f"Firm {i}", "title": title, "label": label}
            for i in range(20) for title, label in
            (("Data Engineer", "consider"), ("Sales Engineer", "skip"))]
    weights = fit(rows)
    assert score("Data Engineer", weights) > score("Sales Engineer", weights)
    assert score("unseen", weights) == 0
    assert not fit(rows[:4])
    assert employer_fold("Firm, Inc.") == employer_fold("FIRM INC")
    assert pair_credit([1, 2], [1, 3]) == (1.5, 4)
    assert validate(rows)["pairwise_accuracy"] == 1
    assert validate([{**r, "company": "One employer"} for r in rows])["pairwise_accuracy"] == .5

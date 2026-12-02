from rolewatch.demo import DEMO_LABELS, DEMO_PROFILE, DEMO_SOURCES, FIXTURE_ASSESSMENTS, demo_postings


def test_fixture_coverage_and_evidence():
    jobs = demo_postings(DEMO_SOURCES[0])
    by_key = {job["key"]: job for job in jobs}
    assert len(jobs) == len(by_key) == 9
    assert "BR" in by_key["agent"]["countries"]
    assert by_key["ambiguous"]["location_scope"] == "unknown"
    for key, assessment in FIXTURE_ASSESSMENTS.items():
        for evidence in assessment["evidence"]:
            assert evidence["quote"] in by_key[key]["description"]
    assert "english" in DEMO_PROFILE["languages"]
    assert DEMO_LABELS["german"] == "excluded"

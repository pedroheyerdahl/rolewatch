from rolewatch.demo import DEMO_SOURCES, FIXTURE_ASSESSMENTS, demo_postings


def test_fixture_coverage_and_evidence():
    jobs = demo_postings(DEMO_SOURCES[0])
    by_key = {job["key"]: job for job in jobs}
    for key, assessment in FIXTURE_ASSESSMENTS.items():
        for evidence in assessment["evidence"]:
            assert evidence["quote"] in by_key[key]["description"]

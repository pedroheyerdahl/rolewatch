from rolewatch.worker import screening_stage


def test_screening_stage_follows_the_last_completed_step():
    assert screening_stage({"result": {"outcome": "excluded"}}) == "eligibility"
    assert screening_stage({"assessment": {}, "result": {"outcome": "excluded"}}) == "assessment"

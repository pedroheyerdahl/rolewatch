from rolewatch.criteria import open_web_queries


def test_open_web_queries_cover_titles_and_skills_without_employer_or_host_restrictions():
    profile = {"criteria": {"titles": ["Applied AI Engineer", "Data Engineer"],
                            "skills": ["LLM evaluation", "AI research"], "residence": "BR"}}
    plan = open_web_queries(profile)
    text = " ".join(query for _, query in plan)
    assert all(term in text for term in ("Applied AI Engineer", "Data Engineer", "LLM evaluation", "AI research"))
    assert "Brazil" in text and "LATAM" in text
    assert len(plan) <= 5 and len({label for label, _ in plan}) == len(plan)
    assert "site:" not in text


def test_open_web_queries_follow_custom_profile_and_residence():
    plan = open_web_queries({"criteria": {"titles": ["Marine Biologist"], "skills": ["Coral restoration"], "residence": "PT"}})
    text = " ".join(query for _, query in plan)
    assert "Marine Biologist" in text and "Coral restoration" in text and "Portugal" in text
    assert "Brazil" not in text and "Data Engineer" not in text


def test_open_web_queries_handle_empty_criteria_and_bound_maximum():
    assert open_web_queries({"criteria": {"titles": [], "skills": []}}) == []
    plan = open_web_queries({"criteria": {"titles": [f"Role {i}" for i in range(12)],
                                          "skills": [f"Skill {i}" for i in range(24)]}})
    assert len(plan) <= 5
    assert all(f"Role {i}" in " ".join(q for _, q in plan) for i in range(12))
    assert all(f"Skill {i}" in " ".join(q for _, q in plan) for i in range(24))


def test_research_and_analytics_variants_follow_relevant_work():
    plan = open_web_queries({"criteria": {"titles": ["Machine Learning Engineer"],
        "skills": ["LLM and agent evaluation", "Data modeling"]}})
    queries = [query.lower() for _, query in plan]
    assert any("research engineer" in query and "evaluation" in query for query in queries)
    assert any("analytics engineer" in query and "data modeling" in query for query in queries)
    unrelated = open_web_queries({"criteria": {"titles": ["Marine Biologist"], "skills": ["Coral restoration"]}})
    assert "research engineer" not in str(unrelated).lower()
    assert "analytics engineer" not in str(unrelated).lower()


def test_research_query_combines_evaluation_and_data_platform_when_profile_matches():
    plan = open_web_queries({"criteria": {"titles": ["AI Engineer", "Data Engineer"],
        "skills": ["LLM evaluation", "Data platform architecture"]}})
    research = next(query.lower() for label, query in plan if "research" in label.lower())
    assert "evaluation" in research and "data pipelines" in research
    plan = open_web_queries({"criteria": {"titles": ["AI Engineer"], "skills": ["LLM evaluation"]}})
    assert "data pipelines" not in str(plan).lower()

"""Synthetic postings and expected assessment outcomes used by tests."""
DEMO_PROFILE = {
    "criteria": {"residence": "BR", "pay_currency": "USD", "salary_minimum": 108_000,
                 "skills": ["Build agent and data systems"]},
    "languages": ["portuguese", "english"],
    "facts": [
        {"id": "context", "text": "Built production context and retrieval systems using RAG, MCP, and knowledge graphs."},
        {"id": "agents", "text": "Owned production agent workflows, tool use, durable execution, and evaluation harnesses."},
        {"id": "data", "text": "Led data platform and analytics engineering, including SQL models and cloud data pipelines."},
        {"id": "languages", "text": "Portuguese native and fluent English. Intermediate Spanish."},
    ],
}

_ROWS = [
    ("agent", "Senior Agent Systems Engineer", "Northstar AI", "Worldwide remote", "Build and own production agent orchestration, tool execution, context retrieval and evaluation systems. Senior hands-on role. Brazil explicitly eligible. Annual salary USD 190000.", "eligible", 190000),
    ("data", "Staff Data Platform Engineer", "Atlas Data", "Brazil remote", "Own architecture and implementation of the data platform, ingestion pipelines, governance and reliability. Staff technical leadership. Brazil eligible. Compensation not disclosed.", "eligible", None),
    ("ambiguous", "Senior AI Platform Engineer", "Signal Labs", "Remote", "Implement LLM context services, MCP integrations and agent evaluation infrastructure. Brazil eligibility is not specified. Compensation not disclosed.", "unknown", None),
    ("lowpay", "Lead Data Platform Engineer", "Small Data Co", "Brazil remote", "Lead implementation of the central data platform and production pipelines. Brazil eligible. Salary USD 85000 annually.", "eligible", 85000),
    ("modest", "Principal Data Engineer", "Harbor Analytics", "Latin America remote", "Own production data platform architecture and critical ingestion systems. Brazil eligible. Salary USD 138000 annually.", "eligible", 138000),
]


def screening_postings():
    return [
        {"key": key, "title": title, "company": company, "url": f"https://example.test/jobs/{key}",
         "location": location, "description": description, "salary": f"${salary // 1000}k/year" if salary else "Not disclosed",
         "location_scope": scope, "salary_cap": {"currency": "USD", "annual_maximum": salary} if salary else None,
         "raw": {}}
        for key, title, company, location, description, scope, salary in _ROWS
    ]



def assessment_draft(card, eligibility, **usage):
    from rolewatch.graph import AssessmentDraft, Eligibility, ScreeningFindings

    findings = None if eligibility is None else ScreeningFindings(eligibility=Eligibility.model_validate(eligibility))
    return {"draft": AssessmentDraft(card, findings), "profile_facts": [], **usage}

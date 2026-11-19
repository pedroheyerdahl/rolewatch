"""Synthetic roles and transparent labels for the local portfolio demo."""
DEMO_PROFILE = {
    "country": "Brazil", "languages": ["portuguese", "english"],
    "salary_reference": 144000, "salary_preferred": 185000,
    "facts": [
        {"id": "context", "text": "Built production context and retrieval systems using RAG, MCP, and knowledge graphs."},
        {"id": "agents", "text": "Owned production agent workflows, tool use, durable execution, and evaluation harnesses."},
        {"id": "data", "text": "Led data platform and analytics engineering, including SQL models and cloud data pipelines."},
        {"id": "languages", "text": "Portuguese native and fluent English. Intermediate Spanish."},
    ],
}
DEMO_SOURCES = [{"id": "fixture-board", "name": "Demo AI and Data Employers", "kind": "demo", "url": "fixture://rolewatch", "enabled": True}]

_ROWS = [
    ("agent", "Senior Agent Systems Engineer", "Northstar AI", "Worldwide remote", "Build and own production agent orchestration, tool execution, context retrieval and evaluation systems. Senior hands-on role. Brazil explicitly eligible. Annual salary USD 190000.", ["BR"], "brazil", 190000),
    ("data", "Staff Data Platform Engineer", "Atlas Data", "Brazil remote", "Own architecture and implementation of the data platform, ingestion pipelines, governance and reliability. Staff technical leadership. Brazil eligible. Compensation not disclosed.", ["BR"], "brazil", None),
    ("ambiguous", "Senior AI Platform Engineer", "Signal Labs", "Remote", "Implement LLM context services, MCP integrations and agent evaluation infrastructure. Brazil eligibility is not specified. Compensation not disclosed.", [], "unknown", None),
    ("incidental", "Senior Product Engineer", "Bright SaaS", "Remote worldwide", "Build billing and account settings. The product includes an AI assistant. Brazil eligible. Salary USD 180000 annually.", ["BR"], "brazil", 180000),
    ("german", "Forward Deployed AI Engineer", "Euro Systems", "Remote Germany", "Build agent workflows and retrieval for enterprise customers. Fluent German required. Salary EUR 150000 annually.", ["DE"], "excluded", None),
    ("lowpay", "Lead Data Platform Engineer", "Small Data Co", "Brazil remote", "Lead implementation of the central data platform and production pipelines. Brazil eligible. Salary USD 85000 annually.", ["BR"], "brazil", 85000),
    ("modest", "Principal Data Engineer", "Harbor Analytics", "Latin America remote", "Own production data platform architecture and critical ingestion systems. Brazil eligible. Salary USD 138000 annually.", ["BR"], "brazil", 138000),
    ("context", "Senior Knowledge Systems Engineer", "Index Works", "Global remote", "Build production retrieval, ontology and knowledge graph services for AI products. Brazil is eligible. Compensation undisclosed.", ["BR"], "brazil", None),
]

def demo_postings(source: dict) -> list[dict]:
    if source.get("id") != "fixture-board":
        raise ValueError("Unknown demo source")
    jobs = []
    for key, title, company, location, description, countries, scope, salary in _ROWS:
        jobs.append({"key": key, "title": title, "company": company, "url": f"https://demo.rolewatch.test/jobs/{key}", "location": location, "description": description, "salary": f"${salary // 1000}k/year" if salary else "Not disclosed", "countries": countries, "location_scope": scope, "required_languages": ["german"] if key == "german" else [], "salary_usd_max": salary, "raw": {"demo": True}})
    jobs.insert(7, {**jobs[0], "key": "agent-mirror", "url": "https://demo.rolewatch.test/jobs/agent-mirror", "title": jobs[0]["title"]})
    return jobs

DEMO_LABELS = {"agent": "strong", "data": "strong", "ambiguous": "needs_review", "incidental": "excluded", "german": "excluded", "lowpay": "excluded", "modest": "plausible", "context": "plausible", "agent-mirror": "strong"}

def _assessment(outcome, reason, quote, facts=(), uncertainties=()):
    return {"outcome": outcome, "reason": reason, "evidence": [{"quote": quote, "fact_ids": list(facts)}], "uncertainties": list(uncertainties)}

FIXTURE_ASSESSMENTS = {
    "agent": [_assessment("strong", "Core production agent systems match.", "Build and own production agent orchestration", ["agents"]), _assessment("strong", "Independent review confirms central agent work.", "evaluation systems", ["agents"])],
    "data": [_assessment("strong", "Owns staff level data platform architecture.", "Own architecture and implementation of the data platform", ["data"]), _assessment("strong", "Independent review confirms platform ownership.", "ingestion pipelines", ["data"])],
    "ambiguous": [_assessment("plausible", "Core AI platform duties match, location is unclear.", "MCP integrations and agent evaluation infrastructure", ["context", "agents"], ["Brazil hiring eligibility unknown"]), _assessment("needs_review", "Role fits but location remains unresolved.", "Brazil eligibility is not specified", (), ["Brazil hiring eligibility unknown"])],
    "incidental": [_assessment("excluded", "Main work is generic product engineering.", "Build billing and account settings", ())],
    "modest": [_assessment("plausible", "Core data platform work matches; salary is modestly below reference.", "Own production data platform architecture", ["data"], ["Salary is slightly below reference"]) , _assessment("plausible", "Independent review confirms with compensation gap visible.", "critical ingestion systems", ["data"], ["Salary below reference"])],
    "context": [_assessment("plausible", "Retrieval and knowledge systems align, and the role explicitly accepts Brazil.", "retrieval, ontology and knowledge graph services", ["context"]) , _assessment("plausible", "Independent review confirms the same role and location evidence.", "Brazil is eligible", ["context"])],
    "agent-mirror": [_assessment("strong", "Core production agent systems match.", "Build and own production agent orchestration", ["agents"]), _assessment("strong", "Independent review confirms central agent work.", "evaluation systems", ["agents"])],
}

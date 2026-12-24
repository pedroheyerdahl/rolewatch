"""Inputs to the AI change gate, named at the module binding the workflow reads."""
import argparse
import json
from functools import lru_cache
from hashlib import sha256
from importlib import import_module
from pathlib import Path

from pydantic import BaseModel


STEPS = {
    "index_embedding": (
        "index_match.EMBEDDING_MODEL", "index_match.EMBEDDING_DIMENSIONS", "index_version.EMBEDDING_TEXT_CHARS",
        "index_version.POSTING_TEXT", "index_version.EMBEDDING_INPUT_BYTES",
    ),
    "index_match": (
        "index_match.EMBEDDING_MODEL", "index_match.EMBEDDING_DIMENSIONS", "index_match.BRIEF_TEXT",
        "index_version.EMBEDDING_INPUT_BYTES", "evals.targets.index_match.RRF_K",
        "index_match.CONFIRMED_BOOST",
    ),
    "title_triage": ("title_triage.TITLE_TRIAGE_PROMPT", "title_triage.TitleTriage", "title_triage.TITLE_TRIAGE_MODEL"),
    "screening_fit": (
        "graph.FIT_PROMPT", "graph.FIT_RULES", "graph.FitAssessment", "graph.FIT_MODEL", "graph.FIT_EFFORT",
    ),
    # The order the stages run in. It reaches no model, so it is gated on its own and keys no saved reply.
    "screening_route": ("graph.STAGE_ORDER", "graph.FIT_INPUT_STAGE"),
    "preference_rank": (
        "graph.RANK_PROMPT", "graph.PreferenceRank", "graph.RANK_MODEL", "graph.RANK_EFFORT",
        "graph.RANK_DESCRIPTION_CHARS",
    ),
    "preference_confirmation": (
        "graph.PREFERENCE_CONFLICT_PROMPT", "graph.ConflictConfirmation", "graph.CONFIRMATION_MODEL",
    ),
    "requirement_confirmation": (
        "graph.REQUIREMENT_CONFLICT_PROMPT", "graph.LANGUAGE_CONFLICT_RULE",
        "graph.ConflictConfirmation", "graph.CONFIRMATION_MODEL",
    ),
    "qualification_confirmation": (
        "graph.REQUIREMENT_CONFLICT_PROMPT", "graph.QUALIFICATION_CONFLICT_RULE",
        "graph.ConflictConfirmation", "graph.CONFIRMATION_MODEL",
    ),
    "description_location": (
        "description_facts.LOCATION_PROMPT", "description_facts.LocationReading", "description_facts.LOCATION_MODEL",
        "description_facts.LOCATION_EFFORT", "description_facts.SHORT_LOCATION_EFFORT",
        "description_facts.LOCATION_OUTPUT_LIMIT",
        "description_facts.LOCATION_HEAD_CHARS", "description_facts.LOCATION_CONTEXT", "description_facts.SHORT_LOCATION_CONTEXT",
        "description_facts.LOCATION_PASSAGE_WORDS", "description_facts.AREA_WORDS",
        "posting_facts.MODE_WORDS", "posting_facts.RESIDENCY_WORDS", "description_facts.ANYWHERE_PHRASES", "description_facts.ZONE_OFFSETS",
        "description_facts.ZONE_TOKEN",
        "description_facts.PAY_LINE", "description_facts.PAY_HEADINGS", "description_facts.PAY_HEADING_WORDS",
        "description_facts.LABEL_WORDS", "description_facts.PART_QUALIFIERS", "description_facts.REQUIREMENT_WORDS",
        "description_facts.PLACE_QUALIFIERS", "countries.REGIONS", "countries.COUNTRY_CODES_BY_NAME",
    ),
    "location_invitation": (
        "description_facts.INVITATION_PROMPT", "description_facts.Invitations", "description_facts.MODEL",
        "description_facts.INVITATION_EFFORT",
    ),
    "description_facts": (
        "description_facts.DETAIL_PROMPT", "description_facts.DetailReading", "description_facts.MODEL",
        "description_facts.DETAIL_EFFORT",
        "description_facts.REQUIREMENT_WORDS", "description_facts.DECLINED", "description_facts.EMPLOYMENT_WORDS",
        "description_facts.PAYROLL_WORDS", "description_facts.PLACE_QUALIFIERS", "description_facts.LEVEL_WORDS",
        "description_facts.HEADQUARTERS_WORDS", "description_facts.BARE_DOLLAR",
        "countries.REGIONS", "countries.COUNTRY_CODES_BY_NAME",
    ),
    "eligibility_research": (
        "employer.HEADQUARTERS_QUERY", "employer.RESEARCH_RESULT_LIMIT", "employer.RESEARCH_TEXT_CHARS",
        "employer.RESEARCH_SEARCH_TYPE",
    ),
    "research_facts": (
        "employer.PROMPT", "employer.ResearchReading", "employer.RESEARCH_MODEL", "employer.POSTING_CONTEXT_CHARS",
        "description_facts.HEADQUARTERS_WORDS", "countries.COUNTRY_CODES_BY_NAME",
    ),
    "search_suggestions": (
        "resume._SEARCH_TARGET_PROMPT", "resume.SearchTargetSuggestions", "resume.SUGGESTION_MODEL",
    ),
    "eval_judge": (
        "evals.jev.MODEL", "evals.jev.TIMEOUT", "evals.targets.search_suggestions.JUDGE_INSTRUCTIONS",
        "evals.targets.search_suggestions.JUDGE_THRESHOLD",
    ),
    "audit_search": (
        "index_coverage.AUDIT_COUNTRIES", "index_coverage.AUDIT_FAMILIES",
        "index_coverage.AUDIT_RESULTS_PER_QUERY", "index_coverage.AUDIT_DAYS",
    ),
    "resume_extraction": (
        "resume._RESUME_PROMPT", "resume.ResumeSuggestions", "resume.OPENAI_MODEL", "resume.REASONING_EFFORT",
        "resume.MAX_RESUME_TEXT",
    ),
    "skill_analysis": (
        "application_stats.PROMPT", "application_stats.BatchSkills", "application_stats.OPENAI_MODEL",
        "application_stats.REASONING_EFFORT", "application_stats.BATCH_SIZE",
    ),
    "application_requirements": (
        "application_facts.PROMPT", "application_facts.FormRequirements", "application_facts.MODEL",
        "application_facts.ENGINE", "application_facts.VISA_COUNTRIES",
    ),
    "index_dedup": (
        "index_dedup.PROMPT", "index_dedup.DedupPair", "index_dedup.DedupVerdict", "index_dedup.DEDUP_MODEL",
        "index_dedup.DEDUP_DIFFERENT", "index_dedup.DEDUP_CANDIDATE_LIMIT", "index_dedup.DEDUP_CLOSED_DAYS",
        "index_dedup.DEDUP_DESCRIPTION_CHARS",
    ),
    "site_publisher": (
        "site_publisher.PROMPT", "site_publisher.SitePublisher", "site_publisher.PUBLISHER_MODEL",
        "site_publisher.PUBLISHER_DESCRIPTION_CHARS", "boards.jsonld.EMPLOYER_SAMPLE",
    ),
    "source_discovery_planner": (
        "source_discovery.PROMPT", "source_discovery.SourcePlan", "source_discovery.PLANNER_MODEL",
        "source_discovery.PLAN_HISTORY", "source_discovery.PLAN_HISTORY_DAYS",
        "source_discovery.MAX_DEMAND_GROUPS", "source_discovery.ROTATING_DEMAND_GROUPS",
    ),
    "source_discovery_search": (
        "source_discovery.EMPLOYER_RESULTS", "source_discovery.DEMAND_RESULTS", "source_discovery.EXCLUDED_DOMAINS",
        "source_discovery.MAX_LINKED_POSTINGS", "source_discovery.WIDE_RESULTS",
    ),
    "source_discovery_agent": (
        "source_discovery.AGENT_PROMPT", "source_discovery.AGENT_SCHEMA", "exa_client.AGENT_EFFORT",
        "source_discovery.FEEDBACK_LIMIT", "source_discovery.MIN_YIELDING_EMPLOYERS",
    ),
}

# A constant that moved keeps the name its steps were digested under, so the move alone re-buys no saved reads. Drop
# an entry when its steps' digests change for another reason.
DIGESTED_AS = {
    "title_triage.TITLE_TRIAGE_PROMPT": "graph.TITLE_TRIAGE_PROMPT",
    "title_triage.TitleTriage": "graph.TitleTriage",
    "title_triage.TITLE_TRIAGE_MODEL": "graph.TITLE_TRIAGE_MODEL",
    "evals.jev.MODEL": "jev.MODEL", "evals.jev.TIMEOUT": "jev.TIMEOUT",
    "posting_facts.MODE_WORDS": "criteria.MODE_WORDS", "countries.REGIONS": "criteria.REGIONS",
    "index_version.EMBEDDING_TEXT_CHARS": "index_match.EMBEDDING_TEXT_CHARS",
    "index_version.POSTING_TEXT": "index_match.POSTING_TEXT",
    "index_version.EMBEDDING_INPUT_BYTES": "index_match.EMBEDDING_INPUT_BYTES",
}
# A step keeps the digest its saved reads and replies carry when refs its reply never depended on leave it (the stage
# order left the fit step, and the request's endpoint and cache options the location step), so their leaving re-buys
# nothing. An entry stops matching, and goes, when its step next changes: the digest test fails on one left behind.
SAVED_AS = {
    "12dbbcc9b229ff097c152a999484940035c3a0e75232a4fbe03beb4904b448d2":  # title_triage, before its batch size went
        "988c8584a17559ee1ef8ab05dbe468ae8c7908eefe9f33165af5f922c6b82582",
    "314dc9afdb796a6c6cd9adcb5a25258e9d127a582021af8aec4c8aab9e158c0c":  # screening_fit
        "78f908b781d8d3d1ba8403f378d8e2811162dc15af8123e05f3281e7d558e7b1",
    "514dd404912d7f0516ca6bb668f7a971e9673d05639b06ed52fc2fa930a1c6a1":  # description_location, its reading
        "8163d417faf8ddc7f06157692b10e9bf446ec937f130226b44fb1ed25fbee1f2",
    # Kosovo joined the countries. Grounding every saved read again for it would leave the index unread for a day.
    "c6f5f2e72c5e9237d69c461c632ae9137ac096b865d74891c525bb3438de66f5":  # description_location
        "a82dbf032997857ec5dc82f02bf58e79c5398d30baf535db865abb942448d238",
    "04079f31f1047866a392371d9f9eeaca45fd646248e5428a66b9cbd7310e4924":  # research_facts
        "9f0c2c1f524acbc65e587c43de8350bdc4fbff58f32bc4457825d275fdc0150c",
}
# The refs that shape only how code grounds a step's reply, not the reply. A step that saves the model's reading digests
# it without them, so a change to them grounds the saved readings again instead of buying new ones. MODE_WORDS is not
# one: the location step sends only the passages around those words, and asks no model when the text has none.
GROUNDING_REFS = frozenset({
    "description_facts.ANYWHERE_PHRASES", "description_facts.ZONE_OFFSETS",
    "description_facts.ZONE_TOKEN",
    "description_facts.PAY_LINE", "description_facts.PAY_HEADINGS", "description_facts.PAY_HEADING_WORDS",
    "description_facts.LABEL_WORDS", "description_facts.PART_QUALIFIERS",
    "description_facts.PLACE_QUALIFIERS", "description_facts.REQUIREMENT_WORDS", "description_facts.DECLINED",
    "description_facts.EMPLOYMENT_WORDS", "description_facts.PAYROLL_WORDS", "description_facts.LEVEL_WORDS",
    "description_facts.HEADQUARTERS_WORDS", "description_facts.BARE_DOLLAR",
    "countries.REGIONS", "countries.COUNTRY_CODES_BY_NAME",
})
DIGEST_FILE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "ai_step_digests.json"
# The skill panel freezes batches.
FIXED_EVAL_REFS = {"application_stats.BATCH_SIZE"}


@lru_cache
def _schema_json(schema):
    return schema.model_json_schema()


def _value(ref):
    module, name = ref.rsplit(".", 1)
    value = getattr(import_module(f".{module}", __package__), name)
    if isinstance(value, type) and issubclass(value, BaseModel):
        return _schema_json(value)
    return value


def _digest(refs):
    found = sha256(json.dumps({DIGESTED_AS.get(ref, ref): _value(ref) for ref in refs}, ensure_ascii=False).encode()).hexdigest()
    return SAVED_AS.get(found, found)


def digests(steps=None):
    return {step: _digest(STEPS[step]) for step in (STEPS if steps is None else steps)}


def reading_digests(steps):
    """Each step's digest without its grounding refs: the same while the model would reply the same way."""
    return {step: _digest(ref for ref in STEPS[step] if ref not in GROUNDING_REFS) for step in steps}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", required=True, help="Regenerate the committed step digests")
    parser.parse_args()
    DIGEST_FILE.write_text(json.dumps(digests(), indent=2, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()

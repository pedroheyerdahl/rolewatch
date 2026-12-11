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
        "index_version.EMBEDDING_INPUT_BYTES", "index_match.RANKING_ENGINE", "index_match.RRF_K",
    ),
    "title_triage": ("graph.TITLE_TRIAGE_PROMPT", "graph.TitleTriage", "graph.TITLE_TRIAGE_MODEL",
                     "worker.TITLE_TRIAGE_BATCH"),
    "screening_fit": (
        "graph.FIT_PROMPT", "graph.FIT_RULES", "graph.FitAssessment", "graph.FIT_MODEL",
        "graph.STAGE_ORDER", "graph.FIT_INPUT_STAGE",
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
        "description_facts.LOCATION_EFFORT", "description_facts.LOCATION_OUTPUT_LIMIT",
        "description_facts.LOCATION_ENDPOINT", "description_facts.LOCATION_CACHE_OPTIONS",
        "description_facts.LOCATION_HEAD_CHARS", "description_facts.LOCATION_CONTEXT",
        "description_facts.LOCATION_PASSAGE_WORDS", "description_facts.AREA_WORDS",
        "posting_facts.MODE_WORDS", "description_facts.ANYWHERE_PHRASES", "description_facts.ZONE_OFFSETS",
        "description_facts.ZONE_TOKEN", "description_facts.PAY_HEADINGS", "description_facts.PAY_LINE",
        "description_facts.PLACE_QUALIFIERS", "countries.REGIONS", "countries.COUNTRY_CODES_BY_NAME",
    ),
    "description_facts": (
        "description_facts.DETAIL_PROMPT", "description_facts.DetailReading", "description_facts.MODEL",
        "description_facts.REQUIREMENT_WORDS", "description_facts.DECLINED", "description_facts.EMPLOYMENT_WORDS",
        "description_facts.PAYROLL_WORDS", "description_facts.PLACE_QUALIFIERS", "description_facts.LEVEL_WORDS",
        "description_facts.PREFERRED_WORDS", "description_facts.REQUIRED_WORDS", "description_facts.HEADQUARTERS_WORDS",
        "countries.REGIONS", "countries.COUNTRY_CODES_BY_NAME",
    ),
    "eligibility_research": (
        "employer.HEADQUARTERS_QUERY", "employer.RESEARCH_RESULT_LIMIT", "employer.RESEARCH_TEXT_CHARS",
    ),
    "research_facts": (
        "employer.PROMPT", "employer.ResearchReading", "employer.RESEARCH_MODEL", "employer.POSTING_CONTEXT_CHARS",
        "description_facts.HEADQUARTERS_WORDS", "countries.COUNTRY_CODES_BY_NAME",
    ),
    "discovery_planner": (
        "discovery.PROMPT", "discovery._FEEDBACK_PROMPT", "discovery.DiscoveryStep", "discovery.PLANNER_MODEL",
        "discovery.PLANNER_LEAD_LIMIT", "discovery.DISCOVERY_MAX_SEARCHES", "discovery.DISCOVERY_MAX_INSPECTIONS",
        "discovery.DISCOVERY_MAX_JOBGETHER_LOOKUPS", "discovery.DISCOVERY_MAX_STEPS", "discovery.DISCOVERY_MAX_SECONDS",
        "discovery.DISCOVERY_SEARCHES_PER_STEP", "discovery._FEEDBACK_QUERY_LIMIT",
    ),
    "search_suggestions": (
        "discovery._SEARCH_TARGET_PROMPT", "discovery.SearchTargetSuggestions", "discovery.SUGGESTION_MODEL",
    ),
    "eval_judge": (
        "jev.MODEL", "jev.TIMEOUT", "evals.targets.search_suggestions.JUDGE_INSTRUCTIONS",
        "evals.targets.search_suggestions.JUDGE_THRESHOLD",
    ),
    "discovery_search": ("exa.RESULTS_PER_QUERY", "discovery.DISCOVERY_SEARCHES_PER_STEP"),
    "page_reader": (
        "web_postings._PAGE_PROMPT", "web_postings.Openings", "web_postings.OPENAI_MODEL",
        "web_postings.READER_TURNS", "web_postings.PAGE_TEXT_CHARS", "web_postings.FOLLOW_FETCH_URL_LIMIT",
    ),
    "page_fetch": ("discovery_leads.LEADS_PER_BATCH",),
    "audit_search": (
        "index_coverage.AUDIT_COUNTRIES", "index_coverage.AUDIT_FAMILIES",
        "index_coverage.AUDIT_RESULTS_PER_QUERY", "index_coverage.AUDIT_DAYS",
    ),
    "preferred_selection": (
        "preferred._PROMPT", "preferred.CompanySelection", "preferred.OPENAI_MODEL",
        "preferred.INSPECTIONS_PER_COMPANY", "preferred.MAX_COMPANIES_PER_RUN", "preferred.MAX_ATTEMPTS_PER_DAY",
    ),
    "preferred_search": ("exa.RESULTS_PER_QUERY",),
    "preferred_careers": ("exa.CAREER_SUBPAGE_LIMIT", "preferred.INSPECTIONS_PER_COMPANY"),
    "offer_lookup": ("discovery.DISCOVERY_MAX_JOBGETHER_LOOKUPS",),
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
        "index_dedup.DEDUP_DIFFERENT", "index_dedup.DEDUP_TITLE_FLOOR",
        "index_dedup.DEDUP_CANDIDATE_LIMIT", "index_dedup.DEDUP_CLOSED_DAYS", "index_dedup.DEDUP_DESCRIPTION_CHARS",
        "index_dedup.SHINGLE_CHARS",
    ),
    "extractor_writer": (
        "extracted.PROMPT", "extracted.WriterInput", "extracted.WrittenExtractor", "extracted.WRITER_MODEL",
        "extracted.WRITER_OUTPUT_TOKENS", "extracted.LISTING_INPUT_CHARS", "extracted.DETAIL_INPUT_CHARS",
        "extracted.MAX_LISTING_PAGES", "extracted.MAX_DETAIL_PAGES",
    ),
    "source_discovery_planner": (
        "source_discovery.PROMPT", "source_discovery.SourcePlan", "source_discovery.PLANNER_MODEL",
        "source_discovery.PLAN_HISTORY", "source_discovery.PLAN_HISTORY_DAYS",
    ),
    "source_discovery_search": (
        "source_discovery.RESULTS_PER_QUERY", "source_discovery.EMPLOYER_RESULTS", "source_discovery.EXCLUDED_DOMAINS",
    ),
}

# A constant that moved keeps the name its steps were digested under, so the move alone re-buys no saved reads. Drop
# an entry when its steps' digests change for another reason.
DIGESTED_AS = {
    "posting_facts.MODE_WORDS": "criteria.MODE_WORDS", "countries.REGIONS": "criteria.REGIONS",
    "index_version.EMBEDDING_TEXT_CHARS": "index_match.EMBEDDING_TEXT_CHARS",
    "index_version.POSTING_TEXT": "index_match.POSTING_TEXT",
    "index_version.EMBEDDING_INPUT_BYTES": "index_match.EMBEDDING_INPUT_BYTES",
}
# The refs that shape only how code grounds a step's reply, not the reply. A step that saves the model's reading digests
# it without them, so a change to them grounds the saved readings again instead of buying new ones. MODE_WORDS is not
# one: the location step sends only the passages around those words, and asks no model when the text has none.
GROUNDING_REFS = frozenset({
    "description_facts.ANYWHERE_PHRASES", "description_facts.ZONE_OFFSETS",
    "description_facts.ZONE_TOKEN", "description_facts.PAY_HEADINGS", "description_facts.PAY_LINE",
    "description_facts.PLACE_QUALIFIERS", "description_facts.REQUIREMENT_WORDS", "description_facts.DECLINED",
    "description_facts.EMPLOYMENT_WORDS", "description_facts.PAYROLL_WORDS", "description_facts.LEVEL_WORDS",
    "description_facts.PREFERRED_WORDS", "description_facts.REQUIRED_WORDS", "description_facts.HEADQUARTERS_WORDS",
    "countries.REGIONS", "countries.COUNTRY_CODES_BY_NAME",
})
DIGEST_FILE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "ai_step_digests.json"
# The skill panel freezes batches, and the matching panel always compares every engine.
FIXED_EVAL_REFS = {"application_stats.BATCH_SIZE", "index_match.RANKING_ENGINE"}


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
    return sha256(json.dumps({DIGESTED_AS.get(ref, ref): _value(ref) for ref in refs}, ensure_ascii=False).encode()).hexdigest()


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

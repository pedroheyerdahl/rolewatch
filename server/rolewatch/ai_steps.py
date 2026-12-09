"""Inputs to the AI change gate, named at the module binding the workflow reads."""
import argparse
import json
from hashlib import sha256
from importlib import import_module
from pathlib import Path

from pydantic import BaseModel


STEPS = {
    "index_embedding": (
        "index_match.EMBEDDING_MODEL", "index_match.EMBEDDING_DIMENSIONS", "index_match.EMBEDDING_TEXT_CHARS",
        "index_match.POSTING_TEXT", "index_match.EMBEDDING_INPUT_BYTES",
    ),
    "index_match": (
        "index_match.EMBEDDING_MODEL", "index_match.EMBEDDING_DIMENSIONS", "index_match.BRIEF_TEXT",
        "index_match.EMBEDDING_INPUT_BYTES", "index_match.RANKING_ENGINE", "index_match.RRF_K",
    ),
    "title_triage": ("graph.TITLE_TRIAGE_PROMPT", "graph.TitleTriage", "graph.TITLE_TRIAGE_MODEL",
                     "worker.TITLE_TRIAGE_BATCH"),
    "screening_assessment": ("graph.ASSESSMENT_PROMPT", "graph.ModelAssessment", "graph.ASSESSMENT_MODEL"),
    "pay_confirmation": ("graph.PAY_CONFIRMATION_PROMPT", "graph.PayConfirmation", "graph.CONFIRMATION_MODEL"),
    "preference_confirmation": (
        "graph.PREFERENCE_CONFLICT_PROMPT", "graph.PreferenceConflictConfirmation", "graph.CONFIRMATION_MODEL",
    ),
    "requirement_confirmation": (
        "graph.REQUIREMENT_CONFLICT_PROMPT", "graph.REQUIREMENT_RULES",
        "graph.PreferenceConflictConfirmation", "graph.CONFIRMATION_MODEL",
    ),
    "qualification_confirmation": (
        "graph.REQUIREMENT_CONFLICT_PROMPT", "graph.QUALIFICATION_CONFLICT_RULE",
        "graph.PreferenceConflictConfirmation", "graph.CONFIRMATION_MODEL",
    ),
    "eligibility_followup": ("graph.ELIGIBILITY_PROMPT", "graph.EligibilityFollowup", "graph.ELIGIBILITY_MODEL"),
    "application_boundary_confirmation": ("graph.APPLICATION_BOUNDARY_PROMPT",
                                          "graph.ApplicationBoundaryConfirmation", "graph.CONFIRMATION_MODEL"),
    "remote_option_confirmation": (
        "graph.REMOTE_OPTION_PROMPT", "graph.PreferenceConflictConfirmation", "graph.CONFIRMATION_MODEL",
    ),
    "description_facts": (
        "description_facts.INSTRUCTIONS", "description_facts.RULES", "description_facts.Reading",
        "description_facts.MODEL", "description_facts.ENGINE", "description_facts.EXTRACTION_GROUPING",
        # The rules code checks every value against. A saved result is valid only while they are unchanged.
        "description_facts.MODE_WORDS", "description_facts.ANYWHERE_PHRASES", "description_facts.REQUIREMENT_WORDS",
        "description_facts.DECLINED", "description_facts.EMPLOYMENT_WORDS", "description_facts.PAYROLL_WORDS",
        "description_facts.PAY_HEADINGS", "description_facts.PAY_LINE", "description_facts.TIME_ZONE",
        "description_facts.PLACE_QUALIFIERS", "description_facts.LEVEL_WORDS", "description_facts.PREFERRED_WORDS",
        "description_facts.REQUIRED_WORDS",
    ),
    "eligibility_research": ("employer.RESEARCH_RESULT_LIMIT", "employer.RESEARCH_TEXT_CHARS"),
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
        "evals.targets.index_coverage.AUDIT_COUNTRIES", "evals.targets.index_coverage.AUDIT_FAMILIES",
        "evals.targets.index_coverage.AUDIT_RESULTS_PER_QUERY", "evals.targets.index_coverage.AUDIT_DAYS",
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
    "jev_title_choice": (
        "jev.TITLE_INSTRUCTIONS", "jev.TITLE_CHOICES", "jev.POSTING_WORK_INSTRUCTIONS", "jev.POSTING_WORK_CHOICES",
        "jev.POSTING_TARGET_INSTRUCTIONS", "jev.MODEL", "jev.TITLE_CONFIDENCE_CUTOFF",
        "jev.DESCRIPTION_TARGET_FLOOR", "jev.TIMEOUT",
    ),
    "application_requirements": (
        "application_facts.PROMPT", "application_facts.FormRequirements", "application_facts.MODEL",
        "application_facts.ENGINE", "application_facts.VISA_COUNTRIES",
    ),
    "early_exclusion": (
        "graph.SCREENING_RULES", "graph.REQUIREMENT_RULES", "graph.WORK_OPTIONS_RULES",
        "jev.SCREENING_QUESTION_TEMPLATES", "jev.POSTING_WORK_CHOICES", "jev.MODEL",
        "jev.EVIDENCE_CONFIDENCE_CUTOFF", "jev.TIMEOUT",
    ),
    "index_dedup": (
        "index_dedup.PROMPT", "index_dedup.DedupPair", "index_dedup.DedupVerdict", "index_dedup.DEDUP_MODEL",
        "index_dedup.DEDUP_DIFFERENT", "index_dedup.DEDUP_TITLE_FLOOR",
        "index_dedup.DEDUP_CANDIDATE_LIMIT", "index_dedup.DEDUP_CLOSED_DAYS", "index_dedup.DEDUP_DESCRIPTION_CHARS",
        "index_dedup.SHINGLE_CHARS",
    ),
    "source_discovery_planner": (
        "source_discovery.PROMPT", "source_discovery.SourcePlan", "source_discovery.PLANNER_MODEL",
        "source_discovery.PLAN_HISTORY", "source_discovery.PLAN_HISTORY_DAYS",
    ),
    "source_discovery_search": (
        "source_discovery.RESULTS_PER_QUERY", "source_discovery.EMPLOYER_RESULTS", "source_discovery.EXCLUDED_DOMAINS",
    ),
    "early_exclusion_location_confirmation": (
        "jev.LOCATION_CONFIRMATION", "jev.MODEL", "jev.EVIDENCE_CONFIDENCE_CUTOFF", "jev.TIMEOUT",
    ),
}

DIGEST_FILE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "ai_step_digests.json"
# The skill panel freezes batches, and the matching panel always compares every engine.
FIXED_EVAL_REFS = {"application_stats.BATCH_SIZE", "index_match.RANKING_ENGINE"}


def _value(ref):
    module, name = ref.rsplit(".", 1)
    value = getattr(import_module(f".{module}", __package__), name)
    if isinstance(value, type) and issubclass(value, BaseModel):
        return value.model_json_schema()
    return value


def digests(steps=None):
    return {
        step: sha256(json.dumps({ref: _value(ref) for ref in STEPS[step]}, ensure_ascii=False).encode()).hexdigest()
        for step in (STEPS if steps is None else steps)
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", required=True, help="Regenerate the committed step digests")
    parser.parse_args()
    DIGEST_FILE.write_text(json.dumps(digests(), indent=2, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()

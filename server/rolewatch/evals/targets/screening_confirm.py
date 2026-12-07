"""Run confirmation against the challenge cases' saved primary assessments."""
import json
from hashlib import sha256
from pathlib import Path

from ... import graph
from . import screening


def cases(args):
    fixtures = Path(__file__).resolve().parents[3] / "tests" / "fixtures"
    path = args.dataset or fixtures / "screening_challenge.json"
    recordings = path.parent / "recordings" / path.stem.removesuffix("_eval") / "screening_assessment"
    saved = {}
    for reply_path in sorted(recordings.glob("*/*.0.json")):
        case_hash = reply_path.name.split(".", 1)[0]
        saved.setdefault(case_hash, []).append(reply_path)
    node_states = json.loads(path.read_text(encoding="utf-8")).get("confirmation_inputs", {})
    for case in screening.node_cases(args, "screening_challenge.json", screening.GRAPH_STEPS[1:], ("openai",)):
        envelope = case["input"]
        assessment = node_states.get(case["id"])
        if assessment is None:
            replies = saved.get(sha256(case["id"].encode()).hexdigest(), [])
            if len(replies) == 1:
                assessment = json.loads(replies[0].read_text(encoding="utf-8"))["parsed"]
            elif not replies and graph.facts_gate(envelope["posting"], envelope["profile"]):
                continue
            else:
                raise ValueError(f"Supply a single saved assessment for {case['id']}.")
        yield {**case, "input": {**envelope, "saved_assessment": graph.ModelAssessment.model_validate(assessment).model_dump()}}


def run(case):
    envelope = case["input"]
    findings = graph.ModelAssessment.model_validate(envelope["saved_assessment"])
    facts = graph.profile_facts(envelope["profile"])
    grounded = graph.grounded_model_result(findings, envelope["posting"]["description"], facts)
    draft = graph.AssessmentDraft(grounded, findings)
    return draft, graph.confirm({"input": envelope, "draft": draft, "profile_facts": facts})


def score(case, output):
    draft, confirmed = output
    if issues := confirmed.get("screening_issues"):
        return {"status": "incomplete", "current": "unavailable", "screening_issues": issues}
    before = screening.proposed_card(case["input"], draft)
    after = confirmed["decision"]
    proposed, excluded = before["outcome"] == "excluded", after["outcome"] == "excluded"
    expected = case["expected"]["outcome"] == "excluded"
    return screening.score_node(case, after, unsupported_exclusion_stopped=proposed and not expected and not excluded,
                                real_restriction_lost=proposed and expected and not excluded,
                                proposed_exclusion=proposed)


def summary(rows):
    base = screening.summary(rows)
    return {**base, "unsupported_exclusions_stopped": sum(row.get("unsupported_exclusion_stopped", False) for row in rows),
            "real_restrictions_lost": sum(row.get("real_restriction_lost", False) for row in rows),
            "proposed_exclusions": sum(row.get("proposed_exclusion", False) for row in rows),
            "calls_triggered": sum(len(row["calls"]) for row in rows)}

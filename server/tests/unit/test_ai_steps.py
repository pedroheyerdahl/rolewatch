import ast
import json
from importlib.util import resolve_name
from inspect import Parameter, signature
from pathlib import Path

import pytest

from rolewatch import ai_steps, countries, exa_client, graph, paid_usage
from rolewatch.evals import jev


PACKAGE = Path(ai_steps.__file__).parent


def test_step_digests_match_fixture():
    expected = json.loads(ai_steps.DIGEST_FILE.read_text())
    actual = ai_steps.digests()
    changed = sorted(step for step in expected.keys() | actual.keys() if expected.get(step) != actual.get(step))
    assert not changed, (
        f"AI steps changed: {', '.join(changed)}. The pull request needs a paired scorecard for each changed step. "
        "Regenerate the digests with python -m rolewatch.ai_steps --write."
    )


def test_provider_step_literals_are_registered():
    literals = {
        node.value.value
        for path in PACKAGE.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.keyword) and node.arg == "step"
        and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)
    }
    assert literals <= ai_steps.STEPS.keys()


def test_ai_constants_are_read_from_their_owning_module():
    listed = {ref for refs in ai_steps.STEPS.values() for ref in refs}
    copied = set()
    for path in PACKAGE.rglob("*.py"):
        package = ".".join(("rolewatch", *path.relative_to(PACKAGE).parts[:-1]))
        for node in ast.parse(path.read_text()).body:
            # Function-local imports resolve the current value when the function runs.
            if not isinstance(node, ast.ImportFrom):
                continue
            module = resolve_name("." * node.level + (node.module or ""), package).removeprefix("rolewatch.")
            copied.update(ref for name in node.names if (ref := f"{module}.{name.name}") in listed)
    assert not copied, f"Read these constants through their owning module: {sorted(copied)}"


@pytest.mark.parametrize("function", [
    paid_usage.invoke_openai, graph.invoke_screening, exa_client.post, jev.evaluate,
])
def test_provider_entry_points_require_a_keyword_step(function):
    step = signature(function).parameters["step"]
    assert step.kind is Parameter.KEYWORD_ONLY and step.default is Parameter.empty


def test_a_grounding_change_keeps_the_reading_digest_and_a_reply_change_does_not(monkeypatch):
    step = "description_location"
    assert ai_steps.GROUNDING_REFS.issubset(ref for refs in ai_steps.STEPS.values() for ref in refs)
    before = ai_steps.digests([step])[step], ai_steps.reading_digests([step])[step]
    monkeypatch.setattr("rolewatch.countries.REGIONS", {**countries.REGIONS, "eu": ["DE", "FR"]})
    grounded = ai_steps.digests([step])[step], ai_steps.reading_digests([step])[step]
    assert grounded[0] != before[0] and grounded[1] == before[1]
    monkeypatch.setattr("rolewatch.description_facts.LOCATION_PROMPT", "Another prompt")
    replied = ai_steps.digests([step])[step], ai_steps.reading_digests([step])[step]
    assert replied[0] != grounded[0] and replied[1] != grounded[1]


def test_only_the_known_slim_detail_schema_shares_the_previous_fact_cache_key(monkeypatch):
    step = "description_facts"
    assert ai_steps.facts_digest(step) != ai_steps.digests([step])[step]
    monkeypatch.setattr("rolewatch.description_facts.DETAIL_PROMPT", "Another prompt")
    assert ai_steps.facts_digest(step) == ai_steps.digests([step])[step]

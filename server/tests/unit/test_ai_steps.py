import ast
import json
from importlib.util import resolve_name
from inspect import Parameter, signature
from pathlib import Path

import pytest

from rolewatch import ai_steps, exa, exa_client, graph, jev, paid_usage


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
    paid_usage.invoke_openai, graph.invoke_screening, exa_client.post, exa.search, exa.career_subpages,
    exa_client.get_live_pages, jev.evaluate,
])
def test_provider_entry_points_require_a_keyword_step(function):
    step = signature(function).parameters["step"]
    assert step.kind is Parameter.KEYWORD_ONLY and step.default is Parameter.empty

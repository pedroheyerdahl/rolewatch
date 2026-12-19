"""Every fixed message the API shows a user has a translation in the web's error catalog."""
import ast
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SOURCES = ROOT / "server" / "rolewatch"
CATALOG = ROOT / "web" / "lib" / "api-messages.ts"
# Exception classes the API turns into an error message, mapped to the argument holding the text.
RAISED = {"HTTPException": 1, "RunControlError": 1, "PaidUsageLimit": 0, "WorkspaceBlocked": 0, "ProfileTooLarge": 0}
# Modules whose ValueError text reaches the user through request validation.
VALIDATED = ("schedule.py",)


def literal(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def api_messages():
    found = set()
    for path in SOURCES.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ClassDef) and node.name in RAISED:
                # An exception that carries its own fixed message.
                found |= {literal(call.args[0]) for call in ast.walk(node) if isinstance(call, ast.Call) and call.args
                          and getattr(call.func, "attr", None) == "__init__"}
            if not isinstance(node, ast.Raise) or not isinstance(node.exc, ast.Call):
                continue
            name = getattr(node.exc.func, "id", None) or getattr(node.exc.func, "attr", None)
            args = node.exc.args
            if name in RAISED and len(args) > RAISED[name]:
                found.add(literal(args[RAISED[name]]))
            elif name == "ValueError" and path.name in VALIDATED and args:
                found.add(literal(args[0]))
    return found - {None}


def catalog_keys():
    text = CATALOG.read_text()
    keys = re.findall(r"""^  (?:'((?:[^'\\]|\\.)*)'|"((?:[^"\\]|\\.)*)"):\s*\[""", text, re.M)
    return {re.sub(r"\\(.)", r"\1", single or double) for single, double in keys}


def test_api_messages_are_translated():
    missing = sorted(api_messages() - catalog_keys())
    assert not missing, f"Add these to web/lib/api-messages.ts: {missing}"


def test_committed_response_schema_matches_the_api():
    from rolewatch import api

    committed = json.loads((ROOT / "web" / "lib" / "api-schema.json").read_text())
    assert committed == api.response_schema(), "Run `npm run api-schema` in web/ and commit the result."


def test_the_web_words_every_screen_out_code():
    from rolewatch import graph

    catalog = (ROOT / "web" / "lib" / "screening-reasons.ts").read_text()
    reasons = {**graph.EXCLUSION_REASONS, "unplaced": graph.UNPLACED_REASON}
    missing = sorted(code for code, text in reasons.items() if not re.search(rf"\b{code}:\s+'{re.escape(text)}'", catalog))
    assert not missing, f"Add these to screenOutReasons in web/lib/screening-reasons.ts: {missing}"

"""Stable hashes for JSON content used in stored keys and versions."""
import ast
import hashlib
import json
from pathlib import Path


def digest(data) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def code_revision(*names) -> str:
    """A revision of what these package files do. Comments, docstrings and layout don't change it."""
    contents = []
    for name in names:
        content = (Path(__file__).parent / name).read_bytes()
        if name.endswith(".py"):
            tree = ast.parse(content)
            for node in ast.walk(tree):
                if isinstance(body := getattr(node, "body", None), list):
                    # A docstring is a statement that is only a constant, which does nothing.
                    node.body = [line for line in body if not (isinstance(line, ast.Expr) and isinstance(line.value, ast.Constant))]
            content = ast.dump(tree).encode()
        contents.append(hashlib.sha256(content).hexdigest())
    return digest(contents)

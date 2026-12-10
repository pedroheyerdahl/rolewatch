"""Committed fixture panels and the provider replies a target inspects before validation."""
import json
from contextlib import contextmanager
from pathlib import Path

from ...paid_usage import provider_observer
from ...store import digest


def read_panel(path):
    """A panel's data and its identity: the version and a digest of the whole file."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if (not isinstance(data, dict) or not isinstance(data.get("version"), str) or not data["version"]
            or not isinstance(data.get("cases"), list) or not data["cases"]):
        raise ValueError("A fixture panel needs a version and cases.")
    return data, {"version": data["version"], "digest": digest(data)}


def case_input(row, panel, step, inputs, expected, *, providers=("openai",), report_fields=None):
    case = {"id": row["id"], "group": row["group"], "split": row["split"], "panel": panel,
            "input": inputs, "expected": expected, "steps": (step,) if isinstance(step, str) else step,
            "providers": providers}
    return case if report_fields is None else {**case, "report_fields": report_fields}


@contextmanager
def parsed_outputs(step):
    """Inspect pre-validation output while the runner still owns recording and budget."""
    observer = provider_observer.get()
    outputs = []

    def observe(provider, name, request, maximum, live_call):
        reply = observer(provider, name, request, maximum, live_call)
        if name == step:
            outputs.append(reply["parsed"])
        return reply

    if observer is None:
        raise RuntimeError("Profile targets must run under the eval runner's provider observer.")
    token = provider_observer.set(observe)
    try:
        yield outputs
    finally:
        provider_observer.reset(token)


def text_key(text):
    return " ".join(text.split()).casefold()

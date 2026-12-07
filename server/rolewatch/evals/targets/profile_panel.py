"""Frozen inputs and provider replies for the three profile evaluations."""
import json
from contextlib import contextmanager
from pathlib import Path

from ...paid_usage import provider_observer
from ...store import digest


def read_panel(args, filename):
    if args.workspace is not None or args.current_brief:
        raise ValueError("Profile panels use frozen synthetic inputs. Omit --workspace and --current-brief.")
    default = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / filename
    data = json.loads((Path(args.dataset) if args.dataset else default).read_text(encoding="utf-8"))
    if not data.get("version") or not data.get("cases"):
        raise ValueError("A profile panel needs a version and cases.")
    return data, {"version": data["version"], "digest": digest(data)}


def case_input(row, panel, step, inputs, expected, *, judge=False):
    return {"id": row["id"], "group": row["group"], "split": row["split"], "panel": panel,
            "input": inputs, "expected": expected, "steps": (step,),
            "providers": ("openai", "jev") if judge else ("openai",)}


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

"""Run a Rolewatch evaluation target against frozen cases."""
import argparse
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, nullcontext, redirect_stdout
from contextvars import copy_context
from decimal import Decimal, InvalidOperation
from functools import partial
from importlib import import_module
from pathlib import Path
from time import perf_counter
from uuid import UUID

from .. import ai_steps, config
from ..paid_usage import provider_observer, replay_provider_calls
from ..store import bind_workspace, digest
from ..telemetry import failure_reason
from . import scorecard
from .recordings import CaseCalls, CaseStopped, Recorder, private_path, write_atomic

PRICING_DATE = "2026-12-06"
WORKERS = 4
RECORDING_METADATA = "recording.json"


def positive(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be positive")
    return number


def dollars(value):
    try:
        number = Decimal(value)
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError("must be a dollar amount") from exc
    if not number.is_finite() or number < 0:
        raise argparse.ArgumentTypeError("must be finite and nonnegative")
    return number


def revision():
    if sha := os.getenv("GITHUB_SHA"):
        return sha
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], text=True, stderr=subprocess.DEVNULL).strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def overrides_for(args, refs, stack, recorded):
    planned = dict(recorded.get("overrides", {}))
    for option in args.set:
        ref, separator, value = option.partition("=")
        if not separator:
            raise ValueError("Use --set module.CONSTANT=value.")
        try:
            planned[ref] = json.loads(value)
        except json.JSONDecodeError:
            planned[ref] = value
    for ref, value in planned.items():
        if ref not in refs:
            raise ValueError(f"Unknown override {ref!r}. Valid constants: {', '.join(sorted(refs)) or '(none)'}.")
        module_name, attr = ref.split(".")
        module = import_module(f"rolewatch.{module_name}")
        existing = getattr(module, attr)
        if isinstance(existing, tuple) and isinstance(value, list):
            value = tuple(value)
        if type(existing) is not type(value) and not (type(existing) is float and type(value) is int):
            raise ValueError(f"{ref} requires a {type(existing).__name__} value.")
        stack.callback(setattr, module, attr, existing)
        setattr(module, attr, value)
    return planned


def evaluate_case(target, case, item_id, repeat, baseline, recorder):
    calls = CaseCalls(item_id)
    input_digest = digest(case["input"])
    pair = {"input_digest": input_digest, "expected": case["expected"],
            "group": case["group"], "split": case["split"]}
    for field in ("label", "quality"):
        if field in case:
            pair[field] = case[field]
    started = perf_counter()
    error = None
    item = dict(case.get("report_fields", {}))
    status = None
    if baseline is not None and (issue := scorecard.pairing_issue(
        baseline.get(item_id), pair, require_completed=not case.get("traffic")
    )):
        status, error = "not_run", issue
    elif case.get("replayable") is False:
        status = "input_unavailable"
    else:
        token = provider_observer.set(partial(recorder.observe, calls))
        try:
            workspace = case.get("workspace")
            if case.get("traffic"):
                # The saved workspace identifies the sample. Recorder owns the evaluation budget.
                scope = bind_workspace(None)
            else:
                scope = bind_workspace(workspace) if workspace is not None else nullcontext()
            with scope:
                item.update(target.score(case, target.run(case)))
        except CaseStopped:
            pass
        except Exception as exc:
            status, error = "error", failure_reason(exc)
        finally:
            provider_observer.reset(token)
    # A production path may catch a provider failure and return a fallback.
    if calls.stopped:
        status, error = calls.stopped.status, str(calls.stopped)
    if status:
        item["status"] = status
        if "current" in item:
            item["current"] = "unavailable"
    item.setdefault("status", "ok")
    if error:
        item["error"] = error
    usage = {"model_calls": len(calls.calls)}
    for field in ("input_tokens", "output_tokens"):
        known = [call[field] for call in calls.calls if call[field] is not None]
        usage[field] = sum(known) if known or not calls.calls else None
    return {**item, **pair, "id": item_id, "repeat": repeat, "calls": calls.calls, "usage": usage,
            "path": " → ".join(call["step"] for call in calls.calls) or "no provider call",
            "cost_usd": scorecard.total(call["dollars"] for call in calls.calls),
            "latency_ms": scorecard.total(call["latency_ms"] for call in calls.calls),
            "elapsed_ms": None if status == "not_run" else round((perf_counter() - started) * 1_000, 3)}


def run_cases(target, cases, args, baseline, recorder):
    # Keep the configured replay providers when work moves to a thread.
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = []
        for repeat in range(1, args.repeat + 1):
            for case in cases:
                item_id = case["id"] if args.repeat == 1 else f"{case['id']}#{repeat}"
                futures.append(pool.submit(copy_context().run, evaluate_case,
                                           target, case, item_id, repeat, baseline, recorder))
        return [future.result() for future in futures]


def read_json(path):
    data = json.load(sys.stdin) if path == "-" else json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object in {path}.")
    return data


def replay_settings(args):
    header = (args.baseline_report or {}).get("header", {})
    # A cache report selects shared reply files even if the directory also holds a recording.
    if header.get("shared_replies", header.get("mode") == "cache"):
        return header
    manifest = args.directory / RECORDING_METADATA
    if manifest.is_file():
        return read_json(manifest)
    report = args.directory / "report.json"
    if report.is_file():
        return read_json(report).get("header", {})
    return header


def run(args, target, baseline, evidence):
    thresholds = scorecard.promotion_thresholds(evidence)
    recorded = replay_settings(args) if args.mode == "replay" else {}
    args.recorded_route = recorded.get("route")
    if args.target == "screening" and args.recorded_route is None and "providers" in recorded:
        args.recorded_route = "jev" if "jev" in recorded["providers"] else "luna"
    shared_replies = args.mode == "cache" or recorded.get("shared_replies", recorded.get("mode") == "cache")
    with ExitStack() as stack:
        stack.enter_context(redirect_stdout(sys.stderr))
        if args.mode == "replay":
            if (args.target == "screening" and not (args.dataset and args.dataset.is_file())
                    and "providers" not in recorded):
                raise ValueError("History replay needs recorded provider settings. Supply the original report with --baseline.")
            stack.enter_context(replay_provider_calls(None, providers=recorded.get("providers", ("openai", "jev"))))
        cases = list(target.cases(args))
        scorecard.index_cases(cases)
        traffic_sample = bool(cases and cases[0].get("traffic"))
        if traffic_sample:
            if args.mode != "replay" and args.max_usd is None:
                raise ValueError("Pass --max-usd for paid runs on a frozen sample.")
            if args.out is None:
                raise ValueError("A private sample report requires --out under data/evals/.")
            args.out = private_path(args.out)
            if args.markdown:
                args.markdown = private_path(args.markdown)
            inputs = {(args.dataset / "sample.json").resolve()}
            if args.baseline and args.baseline != "-":
                inputs.add(Path(args.baseline).resolve())
            if args.promotion_evidence:
                inputs.add(args.promotion_evidence.resolve())
            if args.out in inputs or args.markdown in inputs or args.out == args.markdown:
                raise ValueError("Each report output must differ from the input files and other outputs.")
            if args.mode in ("record", "cache"):
                args.directory = private_path(args.directory)
        panel = cases[0].get("panel") if cases else None
        route = cases[0].get("route") if cases else None
        if baseline is not None and panel and panel != args.baseline_report.get("panel"):
            raise ValueError("Baseline fixture panel differs. Run the baseline on this panel before comparing.")
        steps = sorted({step for case in cases for step in case.get("steps", ())})
        refs = {ref for step in steps for ref in ai_steps.STEPS[step] if ref.split(".")[1].isupper()}
        overrides = overrides_for(args, refs, stack, recorded)
        providers = {provider for case in cases for provider in case.get("providers", ())}
        if args.mode in ("live", "record") or (args.mode == "cache" and "jev" in providers and args.max_usd != 0):
            if "openai" in providers and not config.model_configured():
                raise ValueError("Set OPENAI_API_KEY for a live evaluation.")
            if "jev" in providers and not config.jev_api_key():
                raise ValueError("Set AI_GATEWAY_API_KEY for a live Jev evaluation.")
        step_digests = ai_steps.digests() if steps else {}
        models = {step: sorted({ai_steps._value(ref) for ref in ai_steps.STEPS[step] if ref.endswith("MODEL")})
                  for step in steps}
        recorder = Recorder(args.mode, args.directory, max_usd=args.max_usd, max_calls=args.max_calls,
                            shared_replies=shared_replies, private=traffic_sample and args.mode in ("record", "cache"))
        if args.mode == "record":
            recorder.save(args.directory / RECORDING_METADATA,
                          {"route": route, "providers": sorted(providers), "overrides": overrides, "shared_replies": False})
        rows = run_cases(target, cases, args, baseline, recorder)

    header = {
        "target": args.target, "revision": revision(), "dataset": str(args.dataset) if args.dataset else None,
        "dataset_version": panel["version"] if panel else None,
        "dataset_digest": panel["digest"] if panel else digest(
            [{key: case[key] for key in ("id", "input", "expected", "split", "group")} for case in cases]
        ),
        "split": sorted({case["split"] for case in cases}), "mode": args.mode,
        "route": route or args.target,
        "policy": cases[0].get("policy") if cases else None,
        "models": models, "overrides": overrides,
        "step_digests": {step: step_digests[step] for step in steps}, "providers": sorted(providers),
        "pricing_date": PRICING_DATE, "budget": {"max_usd": float(args.max_usd) if args.max_usd is not None else None,
                                                "max_calls": args.max_calls},
        "repeat": args.repeat, "shared_replies": shared_replies, "thresholds": thresholds,
        "assembly": "current_brief" if args.current_brief else "frozen_brief",
    }
    if traffic_sample:
        # Cached replies reproduce the evidence even when elapsed time and billed spend change.
        header["review_digest"] = digest({
            "workspace": str(cases[0]["workspace"]),
            "settings": {key: header[key] for key in
                         ("target", "dataset_digest", "route", "policy", "models", "overrides", "step_digests", "providers")},
            "items": [{key: item.get(key) for key in
                       ("id", "quality", "status", "current", "result", "screening_issues", "error", "path",
                        "cost_usd", "latency_ms")} for item in rows],
        })
    return scorecard.build_report(header, panel, rows, recorder, target.summary, args.baseline_report, baseline, evidence)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target")
    parser.add_argument("--dataset", type=Path)
    parser.add_argument("--workspace", type=UUID)
    parser.add_argument("--current-brief", action="store_true")
    parser.add_argument("--baseline", help="Earlier JSON report, or - to read it from stdin.")
    parser.add_argument("--set", action="append", default=[], metavar="MODULE.CONSTANT=VALUE")
    modes = parser.add_mutually_exclusive_group()
    for mode in ("record", "replay", "cache"):
        modes.add_argument(f"--{mode}", type=Path, metavar="DIR")
    parser.add_argument("--max-usd", type=dollars)
    parser.add_argument("--max-calls", type=positive)
    parser.add_argument("--repeat", type=positive, default=1)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--markdown", type=Path)
    parser.add_argument("--promotion-evidence", type=Path, help="Block 5 adjudication and fresh traffic measurements.")
    args = parser.parse_args(argv)
    if args.promotion_evidence and args.baseline is None:
        parser.error("--promotion-evidence requires --baseline.")
    if not re.fullmatch(r"[a-z][a-z0-9_]*", args.target):
        parser.error("Use a target module name such as screening.")
    name = f"rolewatch.evals.targets.{args.target}"
    try:
        target = import_module(name)
    except ModuleNotFoundError as exc:
        if exc.name != name:
            raise
        parser.error(f"Unknown target {args.target!r}.")
    args.mode = next((mode for mode in ("record", "replay", "cache") if getattr(args, mode) is not None), "live")
    args.directory = getattr(args, args.mode) if args.mode != "live" else None
    if args.max_calls is None and args.dataset and args.dataset.is_file() and args.target == "screening":
        args.max_calls = 120
    try:
        args.baseline_report = read_json(args.baseline) if args.baseline is not None else None
        baseline = scorecard.index_cases(args.baseline_report.get("items")) if args.baseline_report is not None else None
        evidence = read_json(args.promotion_evidence) if args.promotion_evidence else None
        report = run(args, target, baseline, evidence)
        rendered = json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
        if args.out:
            write_atomic(args.out, lambda file: file.write(rendered))
        else:
            print(rendered, end="")
        if args.markdown:
            markdown = scorecard.markdown(report)
            write_atomic(args.markdown, lambda file: file.write(markdown))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if scorecard.insufficient_coverage(report) or (
        args.mode == "replay" and report.get("comparison", {}).get("changed_cases")
    ):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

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
from shlex import join as shell_join
from time import perf_counter
from uuid import UUID

from .. import ai_steps, config
from ..content_hash import digest
from ..paid_usage import provider_observer, replay_provider_calls
from ..store import bind_workspace
from ..telemetry import failure_reason
from . import jev, scorecard
from .recordings import (
    CaseCalls, CaseStopped, Recorder, dump_json, private_path, read_json, recording_metadata, shared_replies,
    write_atomic, write_json,
)

PRICING_DATE = "2026-12-06"
# Cases wait on model replies, so more of them run at once than there are cores.
WORKERS = 24
DATASET_FILES = ("sample.json", "decisions.json")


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


def overrides_for(options, refs, stack, recorded):
    aliases = {old: ref for ref, old in ai_steps.DIGESTED_AS.items() if ref in refs and old not in refs}

    planned = {aliases.get(ref, ref): value for ref, value in recorded.get("overrides", {}).items()}
    for option in options:
        ref, separator, value = option.partition("=")
        if not separator:
            raise ValueError("Use --set module.CONSTANT=value.")
        ref = aliases.get(ref, ref)
        try:
            planned[ref] = json.loads(value)
        except json.JSONDecodeError:
            planned[ref] = value
    for ref, value in planned.items():
        if ref not in refs:
            raise ValueError(f"Unknown override {ref!r}. Valid constants: {', '.join(sorted(refs)) or '(none)'}.")
        module_name, attr = ref.rsplit(".", 1)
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
    # A target can pair on the frozen input alone, leaving out what it derives from it with current code.
    input_digest = digest(case.get("pairing_input", case["input"]))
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
    production_calls = [call for call in calls.calls if call["step"] != "eval_judge"]
    return {**item, **pair, "id": item_id, "repeat": repeat, "calls": calls.calls, "usage": usage,
            "path": " → ".join(call["step"] for call in production_calls) or "no provider call",
            "cost_usd": scorecard.total(call["dollars"] for call in production_calls),
            "latency_ms": scorecard.total(call["latency_ms"] for call in production_calls),
            "elapsed_ms": None if status == "not_run" else round((perf_counter() - started) * 1_000, 3)}


def sampled(cases, size):
    """The same `size` cases on every run: each label keeps its share, picked by a hash of the case ID."""
    if size >= len(cases):
        return cases
    by_label = {}
    for case in sorted(cases, key=lambda case: digest(case["id"])):
        by_label.setdefault(case.get("label"), []).append(case)
    keep = {case["id"] for group in by_label.values() for case in group[:max(1, round(size * len(group) / len(cases)))]}
    return [case for case in cases if case["id"] in keep]


def source_digest(dataset):
    """The frozen cases and profile a private set holds, whatever code later derives from them."""
    for name in DATASET_FILES:
        if dataset is not None and (path := dataset / name).is_file():
            data = read_json(path)
            return digest({"profile": data.get("profile"), "cases": data["cases"]})
    return None


def run_cases(target, cases, args, baseline, recorder):
    # Keep the configured replay providers when work moves to a thread.
    with ThreadPoolExecutor(max_workers=args.workers or WORKERS) as pool:
        futures = []
        for repeat in range(1, args.repeat + 1):
            for case in cases:
                item_id = case["id"] if args.repeat == 1 else f"{case['id']}#{repeat}"
                futures.append(pool.submit(copy_context().run, evaluate_case,
                                           target, case, item_id, repeat, baseline, recorder))
        return [future.result() for future in futures]


def print_affected():
    current = read_json(ai_steps.DIGEST_FILE)
    recordings = ai_steps.DIGEST_FILE.parent / "recordings"
    found = False
    for directory in sorted(path for path in recordings.iterdir() if path.is_dir()):
        path = directory / "report.json"
        header = read_json(path)["header"]
        if header.get("overrides"):
            print(f"{directory.name}: saved overrides require a manual check.")
            found = True
            continue
        changed = sorted(step for step, previous in header["step_digests"].items() if current.get(step) != previous)
        if not changed:
            continue
        found = True
        command = ["gh", "workflow", "run", "model-regression.yml", "--ref", "main",
                   "-f", "check=record", "-f", f"target={header['target']}"]
        if dataset := header.get("dataset"):
            command += ["-f", f"dataset={dataset}"]
        if header.get("repeat", 1) != 1:
            command += ["-f", f"repeat={header['repeat']}"]
        print(f"{path.parent.name}: {', '.join(changed)}\n  {shell_join(command)}")
    if not found:
        print("All recording step digests match.")


def rewrite_report(path, saved, baseline, replayed):
    if scorecard.insufficient_coverage(replayed):
        print("Report unchanged because replay could not reproduce every recorded case.", file=sys.stderr)
        return 2
    if any(row["calls"] != baseline[row["id"]].get("calls") for row in replayed["items"]):
        print("Report unchanged because replay changed the recorded provider calls.", file=sys.stderr)
        return 2
    rows = []
    for row in replayed["items"]:
        original = baseline[row["id"]]
        row = row.copy()
        if "elapsed_ms" in original:
            row["elapsed_ms"] = original["elapsed_ms"]
        else:
            row.pop("elapsed_ms", None)
        rows.append(row)
    saved["items"] = rows
    saved["quality"] = replayed["quality"]
    saved["downstream"] = replayed["downstream"]
    saved["header"]["step_digests"] = replayed["header"]["step_digests"]
    if "review_digest" in replayed["header"]:
        saved["header"]["review_digest"] = replayed["header"]["review_digest"]
    write_json(path, saved, rows=True)
    print(f"Rewrote {path}", file=sys.stderr)
    return 0


def replay_settings(args):
    header = (args.baseline_report or {}).get("header", {})
    # A cache report selects shared reply files even if the directory also holds a recording.
    if shared_replies(header):
        return header
    metadata = recording_metadata(args.directory)
    report = args.directory / "report.json"
    if metadata.get("shared_replies") and report.is_file():
        cache_header = read_json(report).get("header", {})
        if shared_replies(cache_header) and cache_header.get("target") == args.target:
            return metadata | {key: cache_header[key] for key in ("providers", "overrides")
                               if key in cache_header}
    return metadata or header


def run(args, target, baseline, evidence):  # noqa: C901
    dataset_name = str(args.dataset) if args.dataset is not None else getattr(target, "DEFAULT_DATASET", None)
    if args.dataset is None and dataset_name is not None:
        args.dataset = Path(__file__).resolve().parents[2] / dataset_name
    if (args.workspace is not None or args.current_brief) and not getattr(target, "ACCEPTS_WORKSPACE", False):
        raise ValueError(f"{args.target} runs on frozen inputs. Omit --workspace and --current-brief.")
    thresholds = scorecard.promotion_thresholds(evidence)
    recorded = replay_settings(args) if args.mode == "replay" else {}
    if configure := getattr(target, "configure", None):
        configure(args, recorded)
    shared = args.mode == "cache" or shared_replies(recorded)
    if shared and args.repeat > 1:
        # A shared cache serves every run of a case the same reply, so repeats would measure no variation.
        raise ValueError("Repeated runs need one reply per run. Repeat with --record or a live run, not a reply cache.")
    with ExitStack() as stack:
        stack.enter_context(redirect_stdout(sys.stderr))
        if args.mode == "replay":
            stack.enter_context(replay_provider_calls(None, providers=recorded.get("providers", ("openai", "jev"))))
        cases = list(target.cases(args))
        scorecard.index_cases(cases)
        source = source_digest(args.dataset)
        if baseline is not None:
            earlier = args.baseline_report["header"]
            if source and earlier.get("source_digest") not in (None, source):
                raise ValueError("The baseline ran on another copy of this dataset. Pass the same dataset to both runs.")
            # The gate compares whole-run cost and latency, so both runs need the same cases.
            if earlier.get("sample") != args.sample:
                raise ValueError("The baseline ran another sample. Pass the same --sample to both runs.")
        if args.sample:
            cases = sampled(cases, args.sample)
        traffic = bool(cases and cases[0].get("traffic"))
        # Traffic samples, the decision set and other workspace data stay private.
        private = traffic or bool(cases and cases[0].get("private"))
        if private:
            if args.mode != "replay" and args.max_usd is None:
                raise ValueError("Pass --max-usd for paid runs on a private set.")
            if args.out is None and not args.rewrite_report:
                raise ValueError("A private set's report requires --out under data/evals/.")
            if args.rewrite_report:
                private_path(Path(args.baseline))
            if args.out:
                args.out = private_path(args.out)
            if args.markdown:
                args.markdown = private_path(args.markdown)
            inputs = set()
            if args.dataset is not None:
                dataset = args.dataset.resolve()
                inputs.add(dataset)
                if dataset.is_dir():
                    inputs.update((dataset / name).resolve() for name in DATASET_FILES)
            if args.baseline and args.baseline != "-":
                inputs.add(Path(args.baseline).resolve())
            if args.promotion_evidence:
                inputs.add(args.promotion_evidence.resolve())
            if args.out in inputs or args.markdown in inputs or (args.out and args.out == args.markdown):
                raise ValueError("Each report output must differ from the input files and other outputs.")
            if args.mode in ("record", "cache"):
                args.directory = private_path(args.directory)
        panel = cases[0].get("panel") if cases else None
        if baseline is not None and panel and panel != args.baseline_report.get("panel"):
            raise ValueError("Baseline fixture panel differs. Run the baseline on this panel before comparing.")
        steps = sorted({step for case in cases for step in case.get("steps", ())})
        refs = {ref for step in steps for ref in ai_steps.STEPS[step] if ref.rsplit(".", 1)[1].isupper()}
        overrides = overrides_for(args.set, refs - ai_steps.FIXED_EVAL_REFS, stack, recorded)
        providers = {provider for case in cases for provider in case.get("providers", ())}
        if args.mode in ("live", "record") or (args.mode == "cache" and "jev" in providers and args.max_usd != 0):
            if "openai" in providers and not config.model_configured():
                raise ValueError("Set OPENAI_API_KEY for a live evaluation.")
            if "jev" in providers and not jev.api_key():
                raise ValueError("Set AI_GATEWAY_API_KEY for a live Jev evaluation.")
        step_digests = ai_steps.digests(steps)
        models = {step: sorted({ai_steps._value(ref) for ref in ai_steps.STEPS[step] if ref.endswith("MODEL")})
                  for step in steps}
        recorder = Recorder(args.mode, args.directory, max_usd=args.max_usd, max_calls=args.max_calls,
                            shared_replies=shared, private=private and args.mode in ("record", "cache"))
        with recorder.capture(providers, overrides=overrides, allow_recording_seed=True):
            rows = run_cases(target, cases, args, baseline, recorder)

    header = {
        "target": args.target, "revision": revision(),
        "dataset": dataset_name, "source_digest": source, "sample": args.sample,
        "dataset_version": panel["version"] if panel else None,
        "dataset_digest": panel["digest"] if panel else digest(
            [{key: case[key] for key in ("id", "input", "expected", "split", "group")} for case in cases]
        ),
        "split": sorted({case["split"] for case in cases}), "mode": args.mode,
        "route": args.target,
        "policy": cases[0].get("policy") if cases else None,
        "models": models, "overrides": overrides,
        "step_digests": step_digests, "providers": sorted(providers),
        "pricing_date": PRICING_DATE, "budget": {"max_usd": float(args.max_usd) if args.max_usd is not None else None,
                                                "max_calls": args.max_calls},
        "repeat": args.repeat, "shared_replies": shared, "traffic": traffic, "thresholds": thresholds,
        "assembly": "current_brief" if args.current_brief else "frozen_brief",
    }
    review_workspace = cases[0]["workspace"] if traffic else None
    return scorecard.build_report(header, panel, rows, recorder, target, args.baseline_report, baseline,
                                  evidence, review_workspace=review_workspace)


def main(argv=None):  # noqa: C901
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", nargs="?")
    parser.add_argument("--affected", action="store_true", help="List recordings with stale step digests.")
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
    parser.add_argument("--repeat", type=positive)
    parser.add_argument("--sample", type=positive, metavar="N", help="Run about N cases, each label keeping its share (at least one).")
    parser.add_argument("--workers", type=positive, help=f"Cases run at once (default {WORKERS}).")
    parser.add_argument("--rewrite-report", action="store_true", help="Refresh the replay directory's report.json.")
    parser.add_argument("--known-misses", type=Path, metavar="JSON",
                        help="Accepted failing cases by recording name. A replay fails when its failing cases differ.")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--markdown", type=Path)
    parser.add_argument("--promotion-evidence", type=Path, help="JSON with adjudicated traffic quality, fresh traffic cost and live p95.")
    args = parser.parse_args(argv)
    if args.affected:
        if args.target or args.rewrite_report or any(getattr(args, mode) for mode in ("record", "replay", "cache")):
            parser.error("Run --affected on its own.")
        try:
            print_affected()
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        return 0
    if args.rewrite_report and not args.replay:
        parser.error("--rewrite-report requires --replay.")
    if args.rewrite_report and args.set:
        parser.error("--rewrite-report uses the recording's saved overrides.")
    if args.known_misses and (not args.replay or args.rewrite_report):
        parser.error("--known-misses checks a --replay.")
    if args.promotion_evidence and args.baseline is None:
        parser.error("--promotion-evidence requires --baseline.")
    if not re.fullmatch(r"[a-z][a-z0-9_]*", args.target or ""):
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
    try:
        if args.rewrite_report:
            destination = args.replay / "report.json"
            resolved = destination.resolve()
            if args.baseline is not None and (args.baseline == "-" or Path(args.baseline).resolve() != resolved):
                raise ValueError("--rewrite-report uses the replay directory's report.json as its baseline.")
            if args.out and args.out.resolve() == resolved:
                args.out = None
            if args.markdown and args.markdown.resolve() == resolved:
                raise ValueError("--rewrite-report needs a different --markdown destination.")
            args.baseline = str(destination)
        args.baseline_report = read_json(sys.stdin if args.baseline == "-" else args.baseline) if args.baseline is not None else None
        if args.rewrite_report:
            header = args.baseline_report["header"]
            if header["target"] != args.target:
                raise ValueError("--rewrite-report requires the recording's original target.")
            if args.dataset is None and header.get("dataset"):
                args.dataset = Path(header["dataset"])
            if args.repeat is None:
                args.repeat = header.get("repeat", 1)
        args.repeat = args.repeat or 1
        baseline = scorecard.index_cases(args.baseline_report.get("items")) if args.baseline_report is not None else None
        evidence = read_json(args.promotion_evidence) if args.promotion_evidence else None
        report = run(args, target, baseline, evidence)
        if args.out:
            write_json(args.out, report, rows=True)
        elif not args.rewrite_report:
            dump_json(report, sys.stdout, rows=True)
        if args.markdown:
            markdown = scorecard.markdown(report, target)
            write_atomic(args.markdown, lambda file: file.write(markdown))
        if args.rewrite_report and rewrite_report(destination, args.baseline_report, baseline, report):
            return 2
        if report.get("gate", {}).get("reason") in ("unstable_decisions", "decision_regression"):
            return 2
        if args.rewrite_report:
            return 0
        if args.known_misses:
            accepted = read_json(args.known_misses).get(args.directory.name, {})
            failing = report["quality"].get("failures", {}).keys()
            if new := sorted(failing - accepted.keys()):
                print(f"Failing cases outside {args.known_misses}: {', '.join(new)}. Fix them, or accept each with a "
                      "reason and an owner.", file=sys.stderr)
            if fixed := sorted(accepted.keys() - failing):
                print(f"Accepted misses that now pass: {', '.join(fixed)}. Remove them from {args.known_misses}.",
                      file=sys.stderr)
            if new or fixed:
                return 2
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if scorecard.insufficient_coverage(report) or (
        args.mode == "replay" and report.get("comparison", {}).get("changed_cases")
    ):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

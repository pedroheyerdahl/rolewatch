"""Replay watched-board title triage and review a random sample of dropped openings."""
import argparse
import json
import random
from collections import Counter
from pathlib import Path
from uuid import UUID

from ... import graph, worker
from ...boards import ADAPTERS, validate_source
from ...collector import PartialBoardRead, collect
from ...store import digest
from ..scorecard import completed, index_cases, total


FIXTURE = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "title_triage_eval.json"
DETAIL_READ_USD = 0.0  # Public ATS reads have no per-request charge.
ASSESSMENT_USD = 0.0023  # Rollout measurements: about $0.84 for 364 extra forwards.
LABELS = {"protected", "wasted"}
REVIEW_OUTCOMES = {"opportunity", "other", "unavailable"}


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def build(directory, workspace):
    snapshot = read(directory / "pre-filter-snapshots.json")
    if snapshot.get("workspace_id") != str(workspace):
        raise ValueError("The snapshots must belong to the selected workspace.")
    reference = read(directory / "blind-title-labels.json")
    if reference["sample_seed"] != snapshot["sample_seed"]:
        raise ValueError("Labels refer to a different frozen sample.")
    boards = index_cases(snapshot["cases"])
    sample = index_cases([{"id": row["sample_id"], **row} for row in snapshot["blind_sample"]])
    if len(boards) < 20:
        raise ValueError("At least 20 complete pre-filter board snapshots are required.")
    labels = reference["labels"]
    if sample.keys() != labels.keys() or set(labels.values()) != LABELS:
        raise ValueError("Every sampled title needs a label and both label classes must be represented.")
    labels_by_board = {board_id: {} for board_id in boards}
    for sample_id, row in sample.items():
        board_id = row["board_id"]
        title_id = row["title_id"]
        board = boards.get(board_id)
        if (board is None or not any(title["id"] == title_id and title["title"] == row["title"]
                                    for title in board["unseen_titles"])):
            raise ValueError(f"Frozen title missing for {sample_id}.")
        board_labels = labels_by_board[board_id]
        if str(title_id) in board_labels:
            raise ValueError(f"Repeated title in the frozen sample: {sample_id}.")
        board_labels[str(title_id)] = labels[sample_id]
    for board in boards.values():
        if ({entry["unseen_title_id"] for entry in board["listings"] if entry["unseen_title_id"] is not None}
                != {title["id"] for title in board["unseen_titles"]}
                or any(not any(entry.get("detail_locator", {}).values()) for entry in board["listings"])):
            raise ValueError(f"Incomplete pre-filter listings for board {board['id']}.")
    path = directory / "cases.json"
    write(path, {"cases": [{"id": board["id"], "input": board, "expected": {"labels": labels_by_board[board["id"]]},
                            "group": board["source"]["url"], "split": "private"} for board in boards.values()]})
    return path


def cases(args):
    if args.workspace or args.current_brief:
        raise ValueError("Title triage needs frozen board titles and briefs.")
    for case in read(args.dataset or FIXTURE)["cases"]:
        yield {**case, "steps": ("title_triage", "jev_title_choice")}


def providers():
    graph.validate_title_triage_settings()
    return {"openai", "jev"} if graph.TITLE_TRIAGE_ENGINE == "jev" else {"openai"}


def run(case):
    board = case["input"]
    source = {"title_triage": None}
    select = worker.board_title_filter(source, board["brief"])
    dropped = select(title["title"] for title in board["unseen_titles"])
    return dropped, source.get("title_triage_usage", {})


def score(case, result):
    board = case["input"]
    dropped, usage = result
    labels = case["expected"]["labels"]
    dropped_ids = {title["id"] for title in board["unseen_titles"] if title["title"] in dropped}
    protected_drops = [int(key) for key, label in labels.items() if label == "protected" and int(key) in dropped_ids]
    wasted_forwards = [int(key) for key, label in labels.items() if label == "wasted" and int(key) not in dropped_ids]
    listings = board.get("listings", [])
    kind = board.get("source", {}).get("kind")
    detail_reads = sum(kind == "smartrecruiters" or (kind == "workday" and (
        row["has_job_row"] or (row["unseen_title_id"] is not None and row["unseen_title_id"] not in dropped_ids)))
        for row in listings)
    assessments = sum(not row["has_job_row"] and row["unseen_title_id"] is not None
                      and row["unseen_title_id"] not in dropped_ids for row in listings)
    escalation = {}
    if graph.TITLE_TRIAGE_ENGINE == "jev":
        escalation = {key: usage.get(key, 0) for key in ("escalated_titles", "jev_fallback_titles")}
    return {
        "titles": len(board["unseen_titles"]), "forwarded": len(board["unseen_titles"]) - len(dropped_ids),
        "dropped_title_ids": sorted(dropped_ids), "failed_batches": usage.get("failed_batches", 0),
        **escalation,
        "protected_drops": sorted(protected_drops), "wasted_forwards": sorted(wasted_forwards),
        "detail_reads": detail_reads, "assessments": assessments,
        "failed_checks": ["protected_drop"] if protected_drops else [],
    }


def summary(rows):
    complete = [row for row in rows if completed(row)]
    counts = Counter(label for row in complete for label in row["expected"]["labels"].values())
    titles = sum(row["titles"] for row in complete)
    detail_reads = sum(row["detail_reads"] for row in complete)
    assessments = sum(row["assessments"] for row in complete)
    escalated = sum(row.get("escalated_titles", 0) for row in complete)
    return {
        "primary_errors": sum(len(row["protected_drops"]) for row in complete),
        "primary_denominator": counts["protected"],
        "secondary_errors": sum(len(row["wasted_forwards"]) for row in complete),
        "secondary_denominator": counts["wasted"],
        "labeled_titles": sum(counts.values()), "titles": titles,
        "failed_batches": sum(row["failed_batches"] for row in complete),
        "escalated_titles": escalated, "escalated_share": escalated / titles if titles else None,
        "jev_fallback_titles": sum(row.get("jev_fallback_titles", 0) for row in complete),
        "downstream": {
            "outcomes": {}, "forwarded": sum(row["forwarded"] for row in complete),
            "detail_reads": detail_reads, "assessments": assessments,
            "unit_cost_usd": {"detail_read": DETAIL_READ_USD, "assessment": ASSESSMENT_USD},
            "cost_usd": detail_reads * DETAIL_READ_USD + assessments * ASSESSMENT_USD,
        },
    }


def audit_cases(dataset, baseline, candidate, *, seed, limit):
    arms = {name: index_cases(report["items"]) for name, report in (("baseline", baseline), ("candidate", candidate))}
    boards = index_cases(dataset)
    if any(arm.keys() != boards.keys() for arm in arms.values()):
        raise ValueError("Both arms must cover the same frozen boards.")
    drops = []
    for board_id, case in sorted(boards.items()):
        rows = {name: arm[board_id] for name, arm in arms.items()}
        input_digest = digest(case["input"])
        if not all(completed(row) and row.get("input_digest") == input_digest for row in rows.values()):
            raise ValueError(f"Both arms need a completed replay of board {board_id}.")
        dropped = {name: set(row["dropped_title_ids"]) for name, row in rows.items()}
        board = case["input"]
        for entry in board["listings"]:
            dropped_by = [name for name, title_ids in dropped.items() if entry["unseen_title_id"] in title_ids]
            if dropped_by:
                identity = [board_id, entry["opening_id"], entry["detail_locator"]]
                drops.append({**entry, "audit_id": digest(identity)[:20], "dropped_by": dropped_by,
                              "source": board["source"], "brief": board["brief"]})
    drops.sort(key=lambda row: row["audit_id"])
    return random.Random(seed).sample(drops, min(limit, len(drops)))


def fetch_descriptions(sample):
    feeds = {}
    for row in sample:
        source = row["source"]
        kind = source["kind"]
        locator = row["detail_locator"]
        try:
            source = {**source, "url": validate_source(kind, source["url"])}
            if "adapter_target" in locator:
                # These listing adapters validate their own native detail locator before fetching.
                if kind not in ("workday", "smartrecruiters") or not isinstance(locator["adapter_target"], str):
                    raise ValueError("Unsupported native detail locator")
                adapter = ADAPTERS[kind]
                posting = adapter.fetch_detail(source, locator["adapter_target"])
                description = adapter.description(posting) if posting else None
            else:
                board_url = source["url"]
                if board_url not in feeds:
                    feeds[board_url] = {}
                    try:
                        postings = collect(source)
                    except PartialBoardRead as error:
                        postings = error.postings
                    feeds[board_url] = {posting["url"]: posting["description"] for posting in postings}
                description = feeds[board_url].get(locator["url"])
        except (OSError, KeyError, ValueError):
            description = None
        yield {key: row[key] for key in ("audit_id", "title", "brief")} | {
            "description": description or None, "review": None if description else "unavailable",
        }


def audit_summary(sample):
    counts = Counter(row["review"] for row in sample)
    return {"sampled": len(sample), "reviewed_descriptions": counts["opportunity"] + counts["other"],
            "unavailable": counts["unavailable"], "pending_review": counts[None],
            "opportunities_lost": {name: sum(row["review"] == "opportunity" and name in row["dropped_by"]
                                             for row in sample) for name in ("baseline", "candidate")}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", type=Path, metavar="DIR", help="Build cases from frozen private inputs.")
    parser.add_argument("--workspace", type=UUID, help="Workspace that supplied the pre-filter snapshots.")
    commands = parser.add_subparsers(dest="command")
    select = commands.add_parser("sample", help="Fetch descriptions for a blind sample of both arms' drops.")
    for flag in ("dataset", "baseline", "candidate", "out"):
        select.add_argument(f"--{flag}", type=Path, required=True)
    select.add_argument("--seed", type=int, default=3)
    select.add_argument("--limit", type=int, default=30)
    review = commands.add_parser("score", help="Report losses after the sampled descriptions have been reviewed.")
    review.add_argument("directory", type=Path)
    args = parser.parse_args(argv)
    if args.build is not None:
        if args.workspace is None or args.command is not None:
            parser.error("--build requires --workspace and runs separately from the drop audit.")
        try:
            print(build(args.build, args.workspace))
        except (OSError, KeyError, TypeError, ValueError) as exc:
            parser.error(str(exc))
        return
    if args.workspace is not None or args.command is None:
        parser.error("Use --build DIR --workspace UUID, sample, or score.")
    if args.command == "sample":
        if args.limit < 1:
            parser.error("--limit must be positive.")
        sample = audit_cases(read(args.dataset)["cases"], read(args.baseline), read(args.candidate),
                             seed=args.seed, limit=args.limit)
        args.out.mkdir(parents=True, exist_ok=True)
        write(args.out / "sample.json", {"seed": args.seed, "cases": sample})
        write(args.out / "review.json", list(fetch_descriptions(sample)))
    else:
        sample = index_cases([{"id": row["audit_id"], **row} for row in read(args.directory / "sample.json")["cases"]])
        reviews = index_cases([{"id": row["audit_id"], **row} for row in read(args.directory / "review.json")])
        if sample.keys() != reviews.keys():
            parser.error("Reviewed openings must match the frozen audit sample.")
        results = []
        for key, row in reviews.items():
            label = row["review"]
            if ((label is not None and label not in REVIEW_OUTCOMES)
                    or bool(row["description"]) == (label == "unavailable")):
                parser.error(f"Invalid review for {key}.")
            results.append({**sample[key], "review": label})
        print(json.dumps(audit_summary(results), indent=2))


if __name__ == "__main__":
    main()


def markdown_details(report, amount, whole):
    quality, downstream = report["quality"], report["downstream"]
    lines = []
    usage = {}
    for key in ("model_calls", "input_tokens", "output_tokens"):
        counts = [row["usage"][key] for row in report["items"]]
        usage[key] = None if None in counts else sum(counts)
    lines.extend([
        "", f"Labeled titles {quality['labeled_titles']}/{quality['titles']} · failed batches {quality['failed_batches']}",
        f"Calls {whole(usage['model_calls'])} · input tokens {whole(usage['input_tokens'])} · "
        f"output tokens {whole(usage['output_tokens'])}",
        f"Estimated downstream detail reads {downstream['detail_reads']} and assessments {downstream['assessments']}",
        f"Units {downstream['unit_cost_usd']} · estimated all-in cost {amount(downstream['all_in_usd'])}",
    ])
    if "comparison" in report:
        lines.append(f"Newly dropped protected titles {sum(map(len, report['comparison']['new_protected_drops'].values()))}")
    return lines


def measure_downstream(downstream, costs):
    return {**downstream, "all_in_usd": total([costs["usd"], downstream["cost_usd"]])}


def compare(comparison, baseline, candidate):
    comparable_ids = (item["version"] for item in comparison["items"] if item["status"] == "comparable")
    comparison["new_protected_drops"] = {
        case_id: newly_dropped for case_id in comparable_ids
        if (newly_dropped := sorted(set(candidate[case_id]["protected_drops"])
                                    - set(baseline[case_id]["protected_drops"])))
    }


def gate_verdict(component, **_):
    # This component omits the description audit and the owner's promotion thresholds.
    verdict = "needs_owner" if component in ("neutral", "pass") else component
    return {"verdict": verdict, "component_verdict": component}

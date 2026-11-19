#!/usr/bin/env python3
"""Compare one-pass and routed model assessments on the synthetic corpus.

Requires a running local database and an explicitly configured model provider.
The command calls the configured model and may incur usage charges.
"""
import argparse
import json
import os
from pathlib import Path
from statistics import median
import sys
from time import perf_counter

from langgraph.checkpoint.memory import InMemorySaver

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
from rolewatch.demo import DEMO_LABELS, DEMO_PROFILE, DEMO_SOURCES, demo_postings
from rolewatch.graph import build_graph, evaluate
from rolewatch.retrieval import embedding_mode
from rolewatch.store import digest


def measure(records):
    accepted = {"strong", "plausible"}
    actual = [record["expected"] in accepted for record in records]
    predicted = [record["result"] in accepted for record in records]
    correct = sum(a and p for a, p in zip(actual, predicted))
    return {
        "labeled_roles": len(records),
        "anchor_labels_matched": sum(record["expected"] == record["result"] for record in records),
        "precision": correct / sum(predicted) if sum(predicted) else None,
        "recall": correct / sum(actual) if sum(actual) else None,
        "routed_to_review": sum(record["result"] == "needs_review" for record in records),
        "model_calls": sum(record["model_calls"] for record in records),
        "input_tokens": sum(record["input_tokens"] for record in records),
        "output_tokens": sum(record["output_tokens"] for record in records),
        "median_seconds": round(median(record["seconds"] for record in records), 3),
        "decisions": records,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-models", action="store_true", help="Confirm calls to the configured provider")
    args = parser.parse_args()
    if not args.run_models or not os.getenv("ROLEWATCH_MODEL"):
        parser.error("Set ROLEWATCH_MODEL and pass --run-models to run the synthetic model comparison")
    graph = build_graph(InMemorySaver())
    comparison = {"one_pass": [], "routed": []}
    facts = DEMO_PROFILE["facts"]
    for posting in demo_postings(DEMO_SOURCES[0]):
        key = posting["key"]
        input_data = dict(posting=posting, profile=DEMO_PROFILE, mode="model",
                          namespace=digest([DEMO_PROFILE, "model", embedding_mode("model")]))
        started = perf_counter()
        first, usage = evaluate({"input": input_data, "profile_facts": facts}, 0)
        comparison["one_pass"].append(dict(
            posting=key, expected=DEMO_LABELS[key], result=first["outcome"],
            seconds=perf_counter() - started, **usage,
        ))
        started = perf_counter()
        graph_result = graph.invoke({"input": input_data}, {"configurable": {"thread_id": key}})
        comparison["routed"].append(dict(
            posting=key, expected=DEMO_LABELS[key], result=graph_result["result"]["outcome"],
            seconds=perf_counter() - started,
            **{metric: graph_result.get(metric, 0) for metric in ("model_calls", "input_tokens", "output_tokens")},
        ))
    print(json.dumps({name: measure(rows) for name, rows in comparison.items()}, indent=2))


if __name__ == "__main__":
    main()

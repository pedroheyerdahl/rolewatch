"""Build the private location benchmark panel from the committed labels and the index's saved postings.

    python -m rolewatch.evals.location_bench --build ../data/evals/location-bench.json

The labels are committed. The posting text is production data and stays under data/evals/.
"""
import argparse
import json
from pathlib import Path

from .. import store
from ..index_store import FULL_FACT_READ_DIGEST
from .recordings import private_path, write_json

LABELS = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "location_bench_labels.json"


def build(conn, destination):
    labels = json.loads(LABELS.read_text(encoding="utf-8"))
    postings = {row["text_digest"]: row for row in conn.execute(f"""
        SELECT DISTINCT ON (text_digest) {FULL_FACT_READ_DIGEST} AS text_digest,
               v.posting->>'title' AS title, v.posting->>'description' AS description
        FROM rolewatch_index.posting_versions v
        WHERE {FULL_FACT_READ_DIGEST}=ANY(%s) ORDER BY text_digest, v.opening_id""",
        ([case["text_digest"] for case in labels["cases"]],))}
    cases = []
    for case in labels["cases"]:
        posting = postings.get(case["text_digest"])
        if posting is None:
            raise ValueError(f"{case['id']} has no saved posting with its labeled text. "
                             "Build the panel on the production index or a restore.")
        description = posting["description"]
        for claim in case["expected_facts"]["work_options"]["claims"]:
            # A span keeps the evidence in the private posting text.
            if (span := claim.pop("quote_span", None)) is not None:
                start, end = span
                if not 0 <= start < end <= len(description) or not description[start:end].strip():
                    raise ValueError(f"{case['id']} has an invalid labeled quote span. Relabel the case.")
                claim["quote"] = description[start:end]
            elif claim["quote"] not in description:
                raise ValueError(f"The saved text of {case['id']} no longer holds its labeled quote. Relabel the case.")
        cases.append(case | {"posting": {"title": posting["title"], "description": posting["description"]}})
    write_json(private_path(destination), labels | {"private": True, "cases": cases}, replace=False)
    return len(cases)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Build the private location benchmark panel.")
    parser.add_argument("--build", type=Path, required=True, metavar="FILE", help="Panel file under data/evals/.")
    args = parser.parse_args(argv)
    try:
        with store.db(control=True, read_snapshot=True) as conn:
            print(json.dumps({"cases": build(conn, args.build)}))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()

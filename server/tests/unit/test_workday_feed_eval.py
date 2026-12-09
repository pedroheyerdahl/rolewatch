import json
from pathlib import Path

from rolewatch.evals import __main__ as evals
from rolewatch.evals.targets import workday_feed
from rolewatch.workday_feed import file_sha256

FIXTURE = Path(__file__).parents[1] / "fixtures" / "workday_feed_eval.json"


def test_a_workday_file_panel_reports_membership_in_window_descriptions_boards_churn_and_checked_drops(tmp_path):
    import pyarrow as pa
    import pyarrow.parquet as pq

    data = json.loads(FIXTURE.read_text())
    files = []
    for published, rows in data["files"].items():
        path = tmp_path / f"{published}.parquet"
        pq.write_table(pa.Table.from_pylist(rows), path)
        files.append({"published": published, "path": path.name, "sha256": file_sha256(path)})
    (tmp_path / "panel.json").write_text(json.dumps({**data, "files": files}))

    assert evals.main(["workday_feed", "--dataset", str(tmp_path), "--out", str(tmp_path / "r.json")]) == 0

    quality = json.loads((tmp_path / "r.json").read_text())["quality"]
    # R1 and the suffixed URL of R6 are in the Dec 9 file, R3 in Dec 8's. R2 left before its find; Gamma is absent.
    assert quality["membership"] == {"found": 3, "references": 5, "outside_window": 1}
    assert quality["described"] == {"rows": 2, "members": 3}
    assert quality["boards"] == {"references": 2, "covered": 1, "per_file": {"2026-12-08": 2, "2026-12-09": 1}}
    assert quality["churn"] == [{"from": "2026-12-08", "to": "2026-12-09", "added": 1, "dropped": 2,
                                 "dropped_on_listed_sites": 1}]
    assert quality["checked_drops"] == {"checked": 3, "by_outcome": {"closed": 1, "live": 2}, "dropped_in_files": 2}


def test_a_panel_file_that_changed_since_it_was_pinned_is_refused(tmp_path):
    (tmp_path / "f.parquet").write_bytes(b"changed")
    (tmp_path / "panel.json").write_text(json.dumps({"files": [{"published": "2026-12-09", "path": "f.parquet",
                                                                "sha256": "0" * 64}], "references": []}))
    try:
        workday_feed.load(str(tmp_path))
    except ValueError as exc:
        assert "pinned hash" in str(exc)
    else:
        raise AssertionError("a changed file loaded")

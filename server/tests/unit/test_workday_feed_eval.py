import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from rolewatch.evals import __main__ as evals
from rolewatch.evals.targets import workday_feed

FIXTURE = Path(__file__).parents[1] / "fixtures" / "workday_feed_eval.json"


@pytest.mark.parametrize("reference_shift", [0, 30], ids=["comparable", "unavailable"])
def test_a_workday_file_panel_reports_membership_only_for_a_comparable_period(tmp_path, capsys, reference_shift):
    import pyarrow as pa
    import pyarrow.parquet as pq

    data = json.loads(FIXTURE.read_text())
    files = {}
    for published, rows in data["files"].items():
        path = tmp_path / f"{published}.parquet"
        pq.write_table(pa.Table.from_pylist(rows), path)
        files[published] = path
    checked = tmp_path / "checked.json"
    checked.write_text(json.dumps(data["checked_drops"]))
    references = tmp_path / "references.json"
    for ref in data["references"]:
        ref["found_at"] = (datetime.fromisoformat(ref["found_at"]) + timedelta(days=reference_shift)).isoformat()
    data["references"][0]["directory"] = str(tmp_path / "wrong-panel")
    references.write_text(json.dumps(data))
    panel = tmp_path / "panel"
    with pytest.raises(FileNotFoundError):
        workday_feed.pin(panel, {**files, "2026-12-10": tmp_path / "missing.parquet"}, data["references"])
    workday_feed.main(["--pin", str(panel), "--references-from", str(references),
                       "--checked", str(checked), *(f"{day}={path}" for day, path in files.items())])

    with pytest.raises(FileExistsError):
        workday_feed.pin(panel, files, data["references"])

    args = ["workday_feed", "--dataset", str(panel), "--out", str(tmp_path / "r.json")]
    if reference_shift:
        with pytest.raises(SystemExit) as error:
            evals.main(args)
        assert error.value.code == 2
        assert "no file observation overlaps a reference window" in capsys.readouterr().err
        assert not (tmp_path / "r.json").exists()
        return
    assert evals.main(args) == 0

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
    with pytest.raises(ValueError, match="pinned hash"):
        workday_feed.load(str(tmp_path))

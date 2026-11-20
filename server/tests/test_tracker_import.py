import os
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from rolewatch.exa import ats_lead
from import_tracker import apply, load_tracker, posting_key, prepare


def test_tracker_statuses_and_ats_identity_are_repeat_safe(tmp_path):
    url = "https://jobs.ashbyhq.com/acme/req-123?utm_source=tracker&source=employee"
    snapshot = {"jobs": [
        {"A": "Company", "B": "Role", "C": "Salary", "D": "Status", "E": "Next step"},
        {"A": "Acme", "B": "Role", "C": "$200k/year", "D": "Submitted", "E": "Await response", "url": url},
        {"A": "Acme", "B": "Other", "C": "Not disclosed", "D": "Decided not to apply", "E": "", "url": "https://example.com/job/2"},
    ]}
    path = tmp_path / "tracker.json"
    import json
    path.write_text(json.dumps(snapshot))

    rows = prepare(load_tracker(path))
    public, declined = rows
    source, requisition = ats_lead(url)
    slug = source["url"].rsplit("/", 1)[-1]
    assert public["key"] == f"ashby:api.ashbyhq.com:{slug}:{requisition}"
    assert public["id"] == prepare(load_tracker(path))[0]["id"]
    assert public["url"] == url
    assert public["salary"] == "$200k/year"
    assert public["status"] == "Submitted"
    assert public["action"] == "Await response"
    assert declined["status"] == "Decided not to apply"
    assert declined["action"] == ""
    counts = apply(rows, (), (), (), dry_run=True)
    assert (counts["application_records"], counts["skipped"]) == (1, 1)


def test_linkless_tracker_record_gets_repeatable_fallback_key():
    assert posting_key("", "Acme", "Role") == posting_key("", "Acme", "Role")


def test_greenhouse_tracker_link_has_the_collector_identity():
    from rolewatch.collector import _normalize

    url = "https://job-boards.greenhouse.io/nortal/jobs/5268613007"
    source = {"kind": "greenhouse", "name": "Nortal", "url": "https://boards-api.greenhouse.io/v1/boards/nortal/jobs"}
    posting = _normalize(source, {"id": 5268613007, "title": "Forward Deployed Engineer", "absolute_url": url})
    assert posting["key"] == posting_key(url + "?gh_src=tracking", "Nortal", posting["title"])


@pytest.mark.skipif(not os.getenv("ROLEWATCH_TEST_DB_URL"), reason="requires a disposable Postgres database")
def test_reimport_updates_an_existing_untouched_job_without_overwriting_edits(monkeypatch):
    from rolewatch.store import db, initialize, record_status

    monkeypatch.setenv("DATABASE_URL", os.environ["ROLEWATCH_TEST_DB_URL"])
    initialize()
    row, = prepare([{"A": "Acme", "B": "Existing Engineer", "D": "Submitted",
                     "url": "https://job-boards.greenhouse.io/acme/jobs/8134357"}])
    with db() as conn:
        conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting)
            VALUES (%s,%s,%s,%s,'original','{}')""", (row["id"], row["title"], row["company"], row["url"]))
    assert apply([row], (), (), (), dry_run=False)["statuses_updated"] == 1
    assert apply([row], (), (), (), dry_run=False)["statuses_updated"] == 0
    with db() as conn:
        assert conn.execute("SELECT status,current_version FROM jobs WHERE id=%s", (row["id"],)).fetchone() == {
            "status": "Submitted", "current_version": "original",
        }
        record_status(conn, row["id"], "Not applied yet")
    assert apply([row], (), (), (), dry_run=False)["statuses_updated"] == 0


def test_xlsx_formula_link_is_preserved(tmp_path):
    path = tmp_path / "tracker.xlsx"
    workbook = '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Jobs" sheetId="1" r:id="rId1"/></sheets></workbook>'
    relationships = '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Target="worksheets/sheet1.xml" Type="worksheet"/></Relationships>'
    sheet = '''<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
      <sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>Company</t></is></c><c r="B1" t="inlineStr"><is><t>Role</t></is></c><c r="C1" t="inlineStr"><is><t>Salary</t></is></c><c r="D1" t="inlineStr"><is><t>Status</t></is></c><c r="E1" t="inlineStr"><is><t>Next step</t></is></c></row>
      <row r="2"><c r="A2" t="inlineStr"><is><t>Acme</t></is></c><c r="B2" t="inlineStr"><is><t>Role</t></is><f>HYPERLINK("https://example.com/job?ref=exact&amp;source=x","Role")</f></c><c r="C2" t="inlineStr"><is><t>Unknown</t></is></c><c r="D2" t="inlineStr"><is><t>Rejected</t></is></c><c r="E2" t="inlineStr"><is><t></t></is></c></row></sheetData></worksheet>'''
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("xl/workbook.xml", workbook)
        archive.writestr("xl/_rels/workbook.xml.rels", relationships)
        archive.writestr("xl/worksheets/sheet1.xml", sheet)
    row = prepare(load_tracker(path))[0]
    assert row["url"] == "https://example.com/job?ref=exact&source=x"

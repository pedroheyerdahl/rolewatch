#!/usr/bin/env python3
"""Import a private Jobs export, focused boards, and known opening identities."""
import argparse
import hashlib
import json
import posixpath
import re
import sqlite3
import zipfile
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

from rolewatch.collector import ats_lead, posting_key as ats_posting_key, validate_source
from rolewatch.store import (STATUSES, add_source, backfill_job_identities, db, digest, find_job_identity,
                            identity_keys, posting_id, record_status, remember_identities)
from psycopg.types.json import Jsonb

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
STATUS_NAMES = {status.casefold(): status for status in STATUSES} | {"not applied": "Not applied yet"}


def _xlsx(path):
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        strings = []
        if "xl/sharedStrings.xml" in names:
            strings = ["".join(t.text or "" for t in item.findall(".//m:t", NS))
                       for item in ET.fromstring(archive.read("xl/sharedStrings.xml")).findall("m:si", NS)]
        relations = {r.get("Id"): r.get("Target") for r in ET.fromstring(
            archive.read("xl/_rels/workbook.xml.rels"))}
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        for sheet in workbook.findall("m:sheets/m:sheet", NS):
            if sheet.get("name") != "Jobs":
                continue
            target = relations[sheet.get(REL + "id")]
            sheet_path = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join("xl", target))
            root = ET.fromstring(archive.read(sheet_path))
            rel_path = posixpath.join(posixpath.dirname(sheet_path), "_rels", posixpath.basename(sheet_path) + ".rels")
            link_rels = ({r.get("Id"): r.get("Target") for r in ET.fromstring(archive.read(rel_path))}
                         if rel_path in names else {})
            links = {h.get("ref"): link_rels.get(h.get(REL + "id"))
                     for h in root.findall("m:hyperlinks/m:hyperlink", NS)}
            rows = []
            for row in root.findall("m:sheetData/m:row", NS):
                values = {}
                for cell in row.findall("m:c", NS):
                    value = cell.findtext("m:v", "", NS)
                    if cell.get("t") == "s":
                        value = strings[int(value)]
                    elif cell.get("t") == "inlineStr":
                        value = "".join(t.text or "" for t in cell.findall(".//m:t", NS))
                    address = cell.get("r")
                    column = re.sub(r"\d", "", address)
                    values[column] = value
                    if column == "B":
                        formula = cell.findtext("m:f", "", NS)
                        match = re.search(r'HYPERLINK\("([^"]+)"', formula, re.I)
                        if match or links.get(address):
                            values["url"] = match[1] if match else links[address]
                if any(values.values()):
                    rows.append(values)
            return rows
    raise ValueError("Workbook must contain a Jobs sheet")


def _validate_header(header):
    expected = {"A": "Company", "B": "Role", "C": "Salary", "D": "Status"}
    if any(header.get(k) != v for k, v in expected.items()) or header.get("E") not in ("Next step", "Next step/Notes"):
        raise ValueError("Expected the current tracker columns: Company, Role, Salary, Status, Next step")


def load_tracker(path):
    path = Path(path)
    records = json.loads(path.read_text())["jobs"] if path.suffix.lower() == ".json" else _xlsx(path)
    header, *rows = records
    _validate_header(header)
    return rows


def posting_key(url, company, title):
    lead = ats_lead(url) if url else None
    if lead:
        source, requisition = lead
        return ats_posting_key(source["kind"], source["url"], requisition)
    return "tracker:" + (url if url else hashlib.sha256((company + "\0" + title).encode()).hexdigest())


def prepare(records):
    rows = {}
    for number, row in enumerate(records, 2):
        company, title = row.get("A", "").strip(), row.get("B", "").strip()
        status = STATUS_NAMES.get(row.get("D", "").strip().casefold())
        if not company or not title or not status:
            raise ValueError(f"Jobs row {number} needs a company, role, and supported status")
        url = row.get("url", "").strip()
        if url:
            parts = urlsplit(url)
            if parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None:
                raise ValueError(f"Jobs row {number} has an invalid posting URL")
        key = posting_key(url, company, title)
        action = row.get("E", "").strip()
        if (len(action) > 100 or "\n" in action or status in ("Rejected", "Decided not to apply")
                or not re.match(r"(?i)^(await|confirm|verify|follow up|schedule|respond|complete|ask|send|review|check|prepare|share|connect|revisit|wait for)\b", action)):
            action = ""
        previous = rows.get(key)
        if previous and previous["status"] != status:
            if status == "Not applied yet":
                continue
            if previous["status"] != "Not applied yet":
                raise ValueError(f"Jobs row {number} has a conflicting status for the same opening")
        rows[key] = {"id": posting_id({"key": key}), "key": key, "company": company, "title": title,
                     "url": url, "salary": row.get("C") or "", "status": status, "action": action}
    return list(rows.values())


def curated_sources(path):
    data = json.loads(Path(path).read_text())
    requested = data["workflow"]["focused_feeds"]
    feeds_by_name = {}
    for row in data["feeds"]:
        feeds_by_name.setdefault(row.get("name"), []).append(row)
    if not requested or len(set(requested)) != len(requested) or any(len(feeds_by_name.get(name, [])) != 1 for name in requested):
        raise ValueError("Focused source names must each resolve to one catalog feed")
    sources = []
    for name in requested:
        feed = feeds_by_name[name][0]
        sources.append((feed.get("company") or name, feed["kind"], validate_source(feed["kind"], feed["url"])))
    return sources


def ledger_keys(path):
    """Read only previously shown/actioned identities and their exact aliases."""
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    with sqlite3.connect(uri, uri=True) as conn:
        conn.row_factory = sqlite3.Row
        selected = conn.execute("""SELECT url,company,title FROM jobs
            WHERE shown_at IS NOT NULL OR decision IN ('tracked','hypothesis','declined','reported')""").fetchall()
        keys = {posting_key(row["url"], row["company"] or "", row["title"] or "") for row in selected}
        aliases = conn.execute("""SELECT a.alias_url,j.company,j.title FROM job_aliases a JOIN jobs j ON j.url=a.job_url
            WHERE j.shown_at IS NOT NULL OR j.decision IN ('tracked','hypothesis','declined','reported')""").fetchall()
        keys.update(posting_key(row["alias_url"], row["company"] or "", row["title"] or "") for row in aliases)
    return keys


def exclusion_aliases(path):
    data = json.loads(Path(path).read_text())
    aliases = set()
    for item in data:
        for alias in [item["name"], *item.get("aliases", [])]:
            aliases.add(" ".join(alias.split()).casefold())
        for domain in item.get("domains", []):
            aliases.add(f"domain:{domain.strip().lower()}")
    return aliases


def apply(rows, sources, exclusions, additional_keys, dry_run):
    known = {row["id"] for row in rows} | {posting_id({"key": key}) for key in additional_keys}
    counts = {"tracker_rows": len(rows),
              "application_records": sum(r["status"] not in ("Not applied yet", "Decided not to apply") for r in rows),
              "skipped": sum(r["status"] == "Decided not to apply" for r in rows),
              "known_jobs": len(known), "sources": len(sources), "employer_exclusions": len(exclusions)}
    if dry_run:
        return counts
    with db() as conn:
        backfill_job_identities(conn)
        for job_id in known:
            conn.execute("INSERT INTO known_jobs(id) VALUES (%s) ON CONFLICT DO NOTHING", (job_id,))
        imported = conn.execute("""SELECT id,url,company,title FROM jobs
                                   WHERE posting->>'tracker_import'='true' AND duplicate_of IS NULL""").fetchall()
        existing_keys = {posting_key(row["url"], row["company"], row["title"]): row["id"] for row in imported}
        counts["statuses_updated"] = 0
        for row in rows:
            if row["status"] == "Not applied yet":
                continue
            material = {"key": row["key"], "title": row["title"], "company": row["company"], "url": row["url"],
                        "location": "Not disclosed", "salary": row["salary"], "description": "", "tracker_import": True}
            if re.search(r"/(?:apply|application|job/apply/\d+)/?$", urlsplit(row["url"]).path, re.I):
                material["application_url"] = row["url"]
            keys = identity_keys(material)
            match = find_job_identity(conn, keys)
            job_id = match["id"] if match else existing_keys.get(row["key"], row["id"])
            existing = conn.execute("""SELECT j.id,j.status,
                    NOT EXISTS (SELECT FROM application_events e WHERE e.job_id=j.id) AS untouched
                FROM jobs j WHERE j.id=%s FOR UPDATE""", (job_id,)).fetchone()
            if existing:
                remember_identities(conn, job_id, keys)
                if existing["status"] == "Not applied yet" and existing["untouched"] and row["status"] != "Unknown":
                    record_status(conn, existing["id"], row["status"])
                    counts["statuses_updated"] += 1
                continue
            version = digest(material)
            conn.execute("""INSERT INTO jobs(id,title,company,url,current_version,posting,status,next_action)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(id) DO NOTHING""",
                (row["id"], row["title"], row["company"], row["url"], version,
                 Jsonb(material), row["status"], row["action"] or None))
            remember_identities(conn, row["id"], keys)
        for source in sources:
            add_source(conn, *source)
        for name in exclusions:
            conn.execute("INSERT INTO employer_exclusions(name) VALUES (%s) ON CONFLICT DO NOTHING", (name,))
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tracker", type=Path, help="Private XLSX export or JSON tracker snapshot")
    parser.add_argument("--source-catalog", type=Path, help="Original private sources.json; imports only workflow.focused_feeds")
    parser.add_argument("--employer-exclusions", type=Path, help="Private JSON array of exact employer exclusion aliases")
    parser.add_argument("--ledger", type=Path, help="Optional legacy ledger.sqlite3, read-only; imports shown/actioned IDs and aliases only")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    rows = prepare(load_tracker(args.tracker))
    sources = curated_sources(args.source_catalog) if args.source_catalog else ()
    exclusions = exclusion_aliases(args.employer_exclusions) if args.employer_exclusions else ()
    keys = ledger_keys(args.ledger) if args.ledger else ()
    print(json.dumps(apply(rows, sources, exclusions, keys, args.dry_run), indent=2))


if __name__ == "__main__":
    main()

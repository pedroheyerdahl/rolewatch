"""Le Forem's open data feed of the job offers it lists in Wallonia, Belgium.

Terms: https://www.leforem.be/open-data.html publishes the offers on the ODWB portal under CC BY-SA 4.0
(https://creativecommons.org/licenses/by-sa/4.0/). A page that shows them credits "Le Forem" and keeps the licence.
The portal takes no key. One export lists every offer, so each read is complete.

Most offers come from partner boards and agencies, named in the source field, and the feed carries no link to their
posting. Le Forem's own offer page is then the opening.
"""
import re
import unicodedata
from datetime import datetime, timezone

from .. import source_http
from ..telemetry import event
from .common import Adapter, format_description

FEED = "https://www.odwb.be/api/explore/v2.1/catalog/datasets/offres-d-emploi-forem/exports/json"
# The portal builds the export as it sends it, which takes over a minute.
EXPORT_TIMEOUT = 300


def _read_board(source):
    rows = source_http.fetch_json(source["url"], timeout=EXPORT_TIMEOUT, user_agent=source_http.CRAWLER_USER_AGENT)
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("Invalid Le Forem export")
    today = datetime.now(timezone.utc).date().isoformat()
    offers, skipped = [], 0
    for row in rows:
        identifier, title = row.get("numerooffreforem"), row.get("titreoffre")
        # One malformed offer is skipped and counted, rather than failing every read.
        if not isinstance(identifier, str) or not identifier.isdecimal() or not title:
            skipped += 1
            continue
        # The export keeps some offers past their last day of publication.
        if str(row.get("datefindiffusion") or "9999") < today:
            continue
        offers.append({**row, "id": identifier, "title": title,
                       "url": f"https://www.leforem.be/recherche-offres/offre-detail/{identifier}",
                       "company": {"name": row.get("nomemployeur")}, "first_published": row.get("datedebutdiffusion")})
    if skipped:
        event("feed_rows_skipped", level="warn", kind="forem", seen=skipped)
    return offers


def localities(raw):
    """Each place of work once. The feed repeats a town in other cases and accents."""
    towns = {}
    for town in raw.get("lieuxtravaillocalite") or []:
        if isinstance(town, str) and town.strip():
            folded = unicodedata.normalize("NFKD", town.strip().casefold())
            towns.setdefault("".join(char for char in folded if not unicodedata.combining(char)), town.strip())
    return list(towns.values())


def places(raw):
    """The towns, or the regions when the offer names no town."""
    regions = [region for region in raw.get("lieuxtravailregion") or [] if isinstance(region, str) and region]
    return localities(raw) or ([", ".join(regions)] if regions else [])


def _joined(value):
    return ", ".join(item for item in value if isinstance(item, str)) if isinstance(value, list) else value


def description(raw):
    return format_description([
        ("Role", raw.get("metier")), ("Sectors", _joined(raw.get("secteurs"))), ("Contract", raw.get("typecontrat")),
        ("Working time", raw.get("regimetravail")), ("Education", _joined(raw.get("niveauxetudes"))),
        ("Languages", _joined(raw.get("langues"))), ("Experience", raw.get("experiencerequise")),
        ("Driving licence", _joined(raw.get("permisdeconduire"))),
    ])


ADAPTER = Adapter(
    (("www.odwb.be",), re.compile(r"/api/explore/v2\.1/catalog/datasets/(offres-d-emploi-forem)/exports/json"), ""),
    feed=(FEED, "Le Forem"), read_board=_read_board, places=places, description=description,
)

"""The employer registry: one key per employer however its boards spell it, and the name it is shown by.

A board names its employer in its own way: a slug in its URL (`cvshealth`), a company field (`CVS Health`), a legal name
(`CVS Health Corp.`). The key drops case, punctuation and legal suffixes, so all of these meet. Each key keeps the best
name any posting gave it, so the index and the inbox show one name and blocked companies match every spelling. A name
fix changes only the registry, never a stored posting, so it creates no posting version and cannot split an opening."""
import re

from cleanco import basename
from psycopg.types.json import Jsonb

from .boards import UNDISCLOSED_EMPLOYER
from .boards.common import employer_brand

# How much a name says about the employer's own spelling. A key keeps the name of the highest quality it was given.
SLUG, SPELLED, STATED = 0, 1, 2
# A slug names the employer as a run of letters and digits. Its own spelling is found as words that spell it out.
_WORD = re.compile(r"\w+")
# Characters that may join the words of a name, as in `U.S. Bank`, `Hy-Vee` or `Wendy's`.
_JOINER = re.compile(r"[\s.&'’\-]{0,3}")
NAME_WORDS = 6
SPELLING_TEXT_CHARS = 20_000


def employer_key(name):
    """The key every spelling of an employer shares: its name without legal suffix, case, spaces or punctuation."""
    name = " ".join((name or "").split())
    key = employer_brand(basename(name)) if name else ""
    # A name that is only a legal form, as `AB` or `Private`, keeps it.
    return key or employer_brand(name)


def stated_name(raw):
    """The employer name a board's payload states for the posting, beside the account it is listed under."""
    company = raw.get("company_name") or raw.get("company")
    if isinstance(company, dict):
        company = company.get("name")
    return " ".join(company.split()) if isinstance(company, str) else ""


def spelling(text, key):
    """How a text writes the employer a slug names, as `CVS Health` for `cvshealth`, or None. The most frequent
    spelling with a capital letter wins, so a URL or a lowercase mention does not."""
    if not key:
        return None
    words = list(_WORD.finditer((text or "")[:SPELLING_TEXT_CHARS]))
    found = {}
    for start, first in enumerate(words):
        if not key.startswith(spelled := first[0].lower()):
            continue
        end = start
        while spelled != key and end + 1 < min(len(words), start + NAME_WORDS):
            gap = text[words[end].end():words[end + 1].start()]
            if not _JOINER.fullmatch(gap) or not key.startswith(spelled + words[end + 1][0].lower()):
                break
            spelled += words[end + 1][0].lower()
            end += 1
        if spelled == key:
            name = text[first.start():words[end].end()]
            if name != name.lower():
                found[name] = found.get(name, 0) + 1
    return max(found, key=found.get) if found else None


def name_claim(posting, board_name):
    """The registry key, name and quality a posting gives its employer, or None when it names none.

    The key comes from the posting's company, so a board's own label for itself (`LinkedIn Job Wrapping` on Artefact's
    board) never joins another employer. A name the payload states is the best name for that key. board_name is the
    account the posting's source is listed under: a company that is only that account is a slug, whose spelling a
    description may show."""
    company = " ".join((posting.get("company") or "").split())
    stated = stated_name(posting.get("raw") or {})
    if not company or company == UNDISCLOSED_EMPLOYER:
        company = stated
    if not (key := employer_key(company)):
        return None
    if stated:
        return key, stated, STATED
    if board_name and employer_brand(company) == employer_brand(board_name):
        if spelled := spelling(posting.get("description"), employer_brand(company)):
            return key, spelled, SPELLED
        return key, company, SLUG
    return key, company, STATED


def to_spell(conn, claims, per_key=3):
    """A few of the slug-named claims, by opening ID, whose key the registry has no better name for yet."""
    slugs = {}
    for opening_id, claim in claims.items():
        if claim and claim[2] == SLUG and len(slugs.setdefault(claim[0], [])) < per_key:
            slugs[claim[0]].append(opening_id)
    if not slugs:
        return []
    named = {row["key"] for row in conn.execute(
        "SELECT key FROM rolewatch_index.employers WHERE key=ANY(%s) AND quality>%s", (list(slugs), SLUG))}
    return sorted(opening_id for key, ids in slugs.items() if key not in named for opening_id in ids)


def register(conn, claims):
    """Save (key, name, quality) claims to the registry. A key takes a name of a higher quality than the one it holds,
    so the name it is shown by only improves."""
    rows = {}
    for key, name, quality in claims:
        if key and (key not in rows or quality > rows[key][1]):
            rows[key] = (name, quality)
    if rows:
        conn.execute("""
            INSERT INTO rolewatch_index.employers AS e (key,name,quality)
            SELECT key,name,quality FROM jsonb_to_recordset(%s) AS r(key text,name text,quality int)
            ON CONFLICT (key) DO UPDATE SET name=EXCLUDED.name,quality=EXCLUDED.quality
            WHERE EXCLUDED.quality>e.quality""",
                     (Jsonb([{"key": key, "name": name, "quality": quality}
                             for key, (name, quality) in sorted(rows.items())]),))

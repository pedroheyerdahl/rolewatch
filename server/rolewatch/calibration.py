"""Local preference ranking learned from explicit job decisions."""
import hashlib
from bisect import bisect_left, bisect_right
import math
import re
from collections import Counter
from functools import lru_cache

from .queues import APPLIED_STATUS_SQL, DECISION_CASE, REAL_JOB


def features(title):
    words = re.findall(r"[^\W_]+", title.casefold())
    words = [{"sr": "senior", "jr": "junior"}.get(word, word) for word in words if len(word) > 1]
    return set(words) | {f"{a} {b}" for a, b in zip(words, words[1:])}


def fit(rows):
    """Smoothed class-conditional title term frequencies. Unknown terms contribute zero."""
    counts = Counter((row["title"], row["label"]) for row in rows)
    return _fit_title_counts(tuple((title, label, count) for (title, label), count in sorted(counts.items())))


@lru_cache(maxsize=32)
def _fit_title_counts(samples):
    counts = {"consider": Counter(), "skip": Counter()}
    totals = Counter()
    for title, label, count in samples:
        for term in features(title):
            counts[label][term] += count
        totals[label] += count
    if min(totals["consider"], totals["skip"]) < 5:
        return {}
    total = totals.total()
    weights = {}
    for term, support in (counts["consider"] + counts["skip"]).items():
        if support < 3:
            continue
        prior = support / total
        applied_rate = (counts["consider"][term] + 10 * prior) / (totals["consider"] + 10)
        skipped_rate = (counts["skip"][term] + 10 * prior) / (totals["skip"] + 10)
        weights[term] = math.log(applied_rate / skipped_rate) * support / (support + 10)
    return weights


def score(title, weights):
    terms = features(title)
    return sum(weights.get(term, 0.0) for term in sorted(terms)) / math.sqrt(max(len(terms), 1))


def employer_fold(name):
    normalized = " ".join(re.findall(r"[^\W_]+", name.casefold()))
    return int.from_bytes(hashlib.sha256(normalized.encode()).digest()[:4], "big") % 5


def pair_credit(applied, skipped):
    """One point per correctly ordered pair, half a point per tie."""
    negatives = sorted(skipped)
    wins = sum((bisect_left(negatives, x) + bisect_right(negatives, x)) / 2 for x in applied)
    return wins, len(applied) * len(negatives)


def validate(rows):
    """Hold whole employers out of training and compare only within their test fold."""
    wins = pairs = evaluated = 0
    inbox_wins = recency_wins = inbox_pairs = inbox_evaluated = 0
    folds = [employer_fold(row["company"]) for row in rows]
    for fold in range(5):
        training = [row for row, group in zip(rows, folds) if group != fold]
        testing = [row for row, group in zip(rows, folds) if group == fold]
        weights = fit(training)
        applied, skipped = [], []
        inbox_applied, inbox_skipped = [], []
        for row in testing:
            preference = score(row["title"], weights)
            positive = row["label"] == "consider"
            (applied if positive else skipped).append(preference)
            if row.get("stratum") == "inbox" and row.get("found_at") is not None:
                (inbox_applied if positive else inbox_skipped).append((preference, row["found_at"]))
        credit, count = pair_credit(applied, skipped)
        wins += credit
        pairs += count
        if count:
            evaluated += len(testing)
        credit, count = pair_credit(inbox_applied, inbox_skipped)
        inbox_wins += credit
        inbox_pairs += count
        if count:
            inbox_evaluated += len(inbox_applied) + len(inbox_skipped)
            recency_wins += pair_credit([date for _, date in inbox_applied], [date for _, date in inbox_skipped])[0]
    return {"decisions": len(rows), "evaluated": evaluated, "pairs": pairs,
            "pairwise_accuracy": wins / pairs if pairs else None,
            "inbox_evaluated": inbox_evaluated, "inbox_pairs": inbox_pairs,
            "inbox_accuracy": inbox_wins / inbox_pairs if inbox_pairs else None,
            "recency_accuracy": recency_wins / inbox_pairs if inbox_pairs else None}


def review_scores(conn, titles):
    # Grouped model inputs capture title edits and deduplication as well as status changes.
    rows = conn.execute(f"""SELECT j.title,{DECISION_CASE} AS label,count(*) AS count
        FROM jobs j WHERE {REAL_JOB} AND j.status IN ({APPLIED_STATUS_SQL},'Decided not to apply')
        GROUP BY j.title, label ORDER BY j.title, label""").fetchall()
    weights = _fit_title_counts(tuple((row["title"], row["label"], row["count"]) for row in rows))
    return {title: score(title, weights) for title in titles} if weights else {}

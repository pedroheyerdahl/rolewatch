"""Deterministic checks of the posting's pay and language."""
import re
from decimal import Decimal
from functools import lru_cache

from langdetect import DetectorFactory, LangDetectException
from langdetect.detector_factory import PROFILES_DIRECTORY

from .collector import posting_pay_cap


_PAY_AMOUNT = re.compile(
    r"(?<![\w.,])(?P<number>\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?"
    r"|\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?"
    r"|\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?)"
    r"(?P<scale>[km]|[ \t]+(?:thousand|million))?(?!\w|[.,]\d)",
    re.I,
)
_PAY_SCALE = {"k": 1000, "thousand": 1000, "m": 1000000, "million": 1000000}


def quoted_annual_maximum(pay, description, currency):
    """Verify quoted pay in the selected currency and annualize the stated period."""
    if not currency or not pay or f"\n{pay.quote}\n" not in f"\n{description}\n" or pay.period_quote not in pay.quote:
        return None
    currency_markers = {
        "USD": r"\bU\.?S\.? dollars\b|\bUS\$",
        "EUR": r"€|\beuros?\b",
        "GBP": r"\bpounds sterling\b|\bBritish pounds\b",
        "BRL": r"\bR\$|\bBrazilian reais\b",
        "CAD": r"\bCA\$|\bCanadian dollars\b",
        "AUD": r"\bAU\$|\bAustralian dollars\b",
    }
    marker = rf"\b{re.escape(currency)}\b"
    if currency in currency_markers:
        marker += "|" + currency_markers[currency]
    if not re.search(marker, pay.quote, re.I):
        return None
    amounts = list(_PAY_AMOUNT.finditer(pay.quote))
    if not 1 <= len(amounts) <= 2 or amounts[-1][0] != pay.maximum:
        return None
    values = []
    for amount in amounts:
        number = amount["number"]
        decimal = re.search(r"[.,](\d{1,2})$", number)
        whole = number[:decimal.start()] if decimal else number
        normalized = re.sub(r"\D", "", whole) + ("." + decimal[1] if decimal else "")
        values.append(Decimal(normalized) * _PAY_SCALE.get((amount["scale"] or "").strip().casefold(), 1))
    if values[0] <= 0 or values[-1] < values[0]:
        return None
    return values[-1] * (12 if pay.period == "month" else 1)


@lru_cache(maxsize=1)
def language_detector():
    factory = DetectorFactory()
    factory.set_seed(0)
    factory.load_profile(PROFILES_DIRECTORY)
    return factory


def posting_language(description):
    sample = description[:4000].strip()
    if len(sample.split()) < 20:
        return None
    detector = language_detector().create()
    detector.append(sample)
    try:
        best = next(iter(detector.get_probabilities()), None)
    except LangDetectException:
        return None
    return best.lang.casefold() if best and best.prob >= 0.90 else None


def published_cap(posting, currency):
    cap = posting_pay_cap(posting) if currency else None
    return cap["annual_maximum"] if cap and cap["currency"] == currency else None

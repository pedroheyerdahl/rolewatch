"""Deterministic checks of quotes, pay, and language in a posting."""
import re
from decimal import Decimal
from functools import lru_cache

from langdetect import DetectorFactory, LangDetectException
from langdetect.detector_factory import PROFILES_DIRECTORY

def matching_posting_quote(quote: str | None, text: str) -> str | None:
    """The quote as the text writes it, ignoring case, whitespace and hyphens between words, or None when the text
    lacks it."""
    quote = (quote or "").strip()
    if not quote:
        return None
    if quote in text:
        return quote
    # A model may copy a hyphen as a space, as `fully remote` for `fully-remote`.
    pattern = r"[\s\-‐–]+".join(re.escape(word) for word in re.split(r"[\s\-‐–]+", quote) if word)
    match = re.search(pattern, text, re.IGNORECASE)
    return match[0] if match else None


_PAY_AMOUNT = re.compile(
    r"(?<![\w.,])(?P<number>\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?"
    r"|\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?"
    r"|\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?)"
    r"(?P<scale>[km]|[ \t]+(?:thousand|million))?(?!\w|[.,]\d)",
    re.I,
)
_PAY_SCALE = {"k": 1000, "thousand": 1000, "m": 1000000, "million": 1000000}
_CURRENCY_MARKERS = {
    "USD": r"\bU\.?S\.? dollars\b|\bUS\$",
    "EUR": r"€|\beuros?\b",
    "GBP": r"\bpounds sterling\b|\bBritish pounds\b",
    "BRL": r"\bR\$|\bBrazilian reais\b",
    "CAD": r"\bCA\$|\bCanadian dollars\b",
    "AUD": r"\bAU\$|\bAustralian dollars\b",
}
_CURRENCY_SUFFIX = re.compile(
    r"(?:[A-Z]{0,3}[$€£]|(?!(?:per|par)\b)[A-Z]{3}\b|" + "|".join(_CURRENCY_MARKERS.values()) + ")", re.I,
)


def _amount_value(amount):
    number = amount["number"]
    decimal = re.search(r"[.,](\d{1,2})$", number)
    whole = number[:decimal.start()] if decimal else number
    normalized = re.sub(r"\D", "", whole) + ("." + decimal[1] if decimal else "")
    return Decimal(normalized) * _PAY_SCALE.get((amount["scale"] or "").strip().casefold(), 1)


def quoted_amount(text, quote):
    """The value of the one amount the text writes, such as 120,000 or $95k, when the quote writes it whole.

    A part of one, such as 90 for 90,000, is none.
    """
    written = [amount[0] for amount in _PAY_AMOUNT.finditer(text)]
    if len(written) != 1:
        return None
    return next((_amount_value(amount) for amount in _PAY_AMOUNT.finditer(quote) if amount[0] == written[0]), None)


def currency_code(marker):
    """The ISO code a written currency marker names. A bare dollar sign reads as USD.

    A range written with a bare dollar sign still keeps no period, because `quoted_pay_terms` verifies only an
    explicit marker, so it never decides a salary setting.
    """
    marker = marker.strip()
    if re.fullmatch(r"[A-Z]{3}", marker):
        return marker
    if marker == "$":
        return "USD"
    return next((code for code, pattern in _CURRENCY_MARKERS.items() if re.fullmatch(pattern, marker, re.I)), None)


def _quoted_maximum(quote, currency):
    marker = rf"\b{re.escape(currency)}\b"
    if currency in _CURRENCY_MARKERS:
        marker += "|" + _CURRENCY_MARKERS[currency]
    if not re.search(marker, quote, re.I):
        return None
    label, separator, value = quote.partition(":")
    numbered_label = bool(separator and _PAY_AMOUNT.search(label)
                          and re.match(rf"\s*(?:{marker})\s*[$€£]?\s*\d", value, re.I))
    if numbered_label:
        # A tier label can contain a level number. A second currency amount is ambiguous.
        if re.search(r"[$€£]|\b[A-Z]{3}\s+\d|\d\s+[A-Z]{3}\b", label):
            return None
        quote = value
    amounts = list(_PAY_AMOUNT.finditer(quote))
    if not 1 <= len(amounts) <= 2 or len(amounts[-1][0]) > 32:
        return None
    if numbered_label:
        tail = quote[amounts[-1].end():].lstrip().removeprefix("(").lstrip()
        suffix = _CURRENCY_SUFFIX.match(tail)
        if suffix and suffix[0] != "$" and not re.fullmatch(marker, suffix[0], re.I):
            return None
        if len(amounts) == 2:
            between = quote[amounts[0].end():amounts[1].start()]
            if not re.fullmatch(rf"\s*(?:{marker})?\s*(?:[-–—]|to|and)\s*(?:{marker})?\s*\$?\s*", between, re.I):
                return None
    values = [_amount_value(amount) for amount in amounts]
    if values[0] <= 0 or values[-1] < values[0]:
        return None
    return amounts[-1][0], values[-1]


def quoted_pay_terms(quote, currency):
    """Read the upper amount and unambiguous cadence from a complete posting line."""
    if not (maximum := _quoted_maximum(quote, currency)):
        return None
    periods = {"year": r"\b(?:year(?:ly)?|annual(?:ly|ized|ised)?|per annum)\b|\bp\.a\.|/\s*yr\b",
               "month": r"\bmonth(?:ly)?\b|/\s*mo\b"}
    cadences = [(period, match[0]) for period, pattern in periods.items() if (match := re.search(pattern, quote, re.I))]
    if len(cadences) == 1:
        period, cadence = cadences[0]
        return maximum[0], period, cadence
    return None


def quoted_annual_maximum(pay, description, currency):
    """Verify quoted pay in the selected currency and annualize the stated period."""
    if not currency or not pay or f"\n{pay.quote}\n" not in f"\n{description}\n" or pay.period_quote not in pay.quote:
        return None
    maximum = _quoted_maximum(pay.quote, currency)
    if not maximum or maximum[0] != pay.maximum:
        return None
    return maximum[1] * (12 if pay.period == "month" else 1)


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
    cap = posting.get("salary_cap")
    return cap["annual_maximum"] if currency and cap and cap["currency"] == currency else None

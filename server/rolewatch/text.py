"""Text helpers with no rolewatch imports, so any module can use them."""
import re
from functools import lru_cache


def text_key(value):
    """Compare names and titles without case or spacing differences."""
    return " ".join((value or "").casefold().split())


def word_pattern(words):
    return re.compile(rf"(?<!\w)(?:{'|'.join(sorted(map(re.escape, words), key=len, reverse=True))})(?!\w)", re.I)


# The words of a heading whose lines are pay, such as `Salary Range` or `Compensation & Equity`. A heading with any other
# word, such as `Compensation & Benefits`, can hold how the employer works, so it is not one. An amount is a number
# after a currency symbol, or one the size of a salary beside an ISO currency code, so "EST 9-5" and "401k PTO" are no
# pay.
PAY_HEADINGS = ("compensation", "salary", "salaries", "pay", "remuneration")
PAY_HEADING_WORDS = PAY_HEADINGS + ("equity", "base", "annual", "total", "range", "ranges", "band", "bands",
                                    "transparency", "information", "details", "and", "&", "the", "our", "expected",
                                    "estimated")
LABEL_WORDS = 6
CURRENCY_CODES = (  # noqa: SIM905
    "AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BRL BSD BTN BWP BYN BZD CAD CDF CHF "
    "CLP CNY COP CRC CUP CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD GNF GTQ GYD HKD HNL HTG "
    "HUF IDR ILS INR IQD IRR ISK JMD JOD JPY KES KGS KHR KMF KPW KRW KWD KYD KZT LAK LBP LKR LRD LSL LYD MAD MDL MGA "
    "MKD MMK MNT MOP MRU MUR MVR MWK MXN MYR MZN NAD NGN NIO NOK NPR NZD OMR PAB PEN PGK PHP PKR PLN PYG QAR RON RSD "
    "RUB RWF SAR SBD SCR SDG SEK SGD SHP SLE SOS SRD SSP STN SVC SYP SZL THB TJS TMT TND TOP TRY TTD TWD TZS UAH UGX "
    "USD UYU UZS VES VND VUV WST XAF XCD XOF XPF YER ZAR ZMW ZWL"
).split()
_SALARY = r"(?<![\d.,])(?:\d{1,3}(?:[.,]\d{3})+|\d{3,}|\d+\s?[kK]\b)"
PAY_LINE = rf"[$€£]\s*\d|\d\s*[$€£]|\b(?P<before>[A-Z]{{3}})\b\s*{_SALARY}|{_SALARY}\s*\b(?P<after>[A-Z]{{3}})\b"


def amount(text):
    """Where the first amount in the text starts and ends. A range counts from its first number, so the amount of
    `150,000 - 180,000 USD` starts at 150,000."""
    for match in re.finditer(PAY_LINE, text):
        if (match["before"] or match["after"] or "USD") in CURRENCY_CODES:
            start = match.start()
            while start and (text[start - 1] in "0123456789., \t-–—$€£"
                             or text[start - 1] in "kK" and text[start - 2:start - 1].isdigit()):
                start -= 1
            while start < match.start() and text[start] in " \t-–—":
                start += 1
            return start, match.end()
    return None


def heading(line):
    """None when the line is no heading, else whether it heads pay alone. A heading is a short line without sentence
    punctuation or an amount."""
    line = line.strip()
    if not line or len(line.split()) > LABEL_WORDS or line[0] in "-•*" or line[-1] in ".!?,;" or amount(line):
        return None
    if ":" in line.rstrip(":"):  # A field and its value inside a section, including a pay tier's location.
        return None
    words = re.findall(r"[\w&]+", line.casefold())
    return any(word in PAY_HEADINGS for word in words) and all(word in PAY_HEADING_WORDS for word in words)


@lru_cache(maxsize=8)
def pay_sections(description):
    """For each line, whether the nearest heading above it in its section heads pay alone. Text after a blank line
    starts a new section, so a heading beyond it does not count."""
    found, nearest, across = [], False, False
    for line in description.split("\n"):
        found.append(nearest)
        if (pay := heading(line)) is not None:
            nearest = across = pay
        elif line.strip():
            across = False
        else:
            nearest = across
    return found

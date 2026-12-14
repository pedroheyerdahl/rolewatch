"""Text helpers with no rolewatch imports, so any module can use them."""


def text_key(value):
    """Compare names and titles without case or spacing differences."""
    return " ".join((value or "").casefold().split())

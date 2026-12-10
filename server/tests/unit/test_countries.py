import pytest

from rolewatch.countries import country_named


@pytest.mark.parametrize(("name", "allow_iso_code", "expected"), [
    ("Trinidad and Tobago", False, "TT"),
    ("Trinidad & Tobago", False, "TT"),
    ("United States of America", False, "US"),
    ("CZE", False, None),
    ("Georgia", False, None),
    ("MX", False, None),
    ("MX", True, "MX"),
    (None, True, None),
])
def test_a_country_is_named_by_any_spelling_or_an_allowed_code(name, allow_iso_code, expected):
    assert country_named(name, allow_iso_code=allow_iso_code) == expected

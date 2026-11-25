import pytest
from django.core.exceptions import ValidationError

from apps.customers.phone import format_phone, normalize_phone, search_digits


@pytest.mark.parametrize(
    "raw",
    [
        "9876543210",
        "98765 43210",
        "098765-43210",
        "919876543210",
        "+91 98765 43210",
        "+91-98765-43210",
        "0091 9876543210",
        "(+91) 98765 43210",
        " 9876543210 ",
    ],
)
def test_indian_mobile_variants_normalize_to_same_value(raw):
    assert normalize_phone(raw) == "+919876543210"


def test_landline_with_std_code():
    assert normalize_phone("022-23456789") == "+912223456789"


def test_international_number_kept():
    assert normalize_phone("+44 20 7946 0958") == "+442079460958"
    assert normalize_phone("001 415 555 2671") == "+14155552671"


@pytest.mark.parametrize(
    "raw",
    ["", "   ", "12345", "98765432", "98765432101234", "+91 98765", "abc9876543210", "0000000000", "+0123456789"],
)
def test_invalid_numbers_rejected(raw):
    with pytest.raises(ValidationError):
        normalize_phone(raw)


def test_search_digits():
    assert search_digits("98765 43210") == "919876543210"
    assert search_digits("43210") == "43210"
    assert search_digits("0987") == "987"
    assert search_digits("123") is None
    assert search_digits("Rahul") is None
    assert search_digits("rahul@example.com") is None


def test_format_phone():
    assert format_phone("+919876543210") == "+91 98765 43210"
    assert format_phone("+442079460958") == "+442079460958"
    assert format_phone("") == ""

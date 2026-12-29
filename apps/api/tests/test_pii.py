import time

import pytest

from atlas.pii import count


@pytest.mark.parametrize(
    ("kind", "text"),
    [
        ("email", "write to priya.n+hr@northwind.example.co.uk today"),
        ("phone", "call +91 98450 12345 after six"),
        ("phone", "call +44 (20) 7946 0958."),
        ("phone", "office (415) 555-0132"),
        ("phone", "office 415-555-0132."),
        ("card", "card 4111 1111 1111 1111."),
        ("card", "card 5500-0000-0000-0004"),
        ("iban", "pay to GB82 WEST 1234 5698 7654 32 by Friday"),
        ("iban", "pay to DE89370400440532013000."),
        ("iban", "BE68 5390 0754 7034 THE END"),
    ],
)
def test_each_type_is_found_once(kind: str, text: str) -> None:
    assert count([text]) == {kind: 1}


@pytest.mark.parametrize(
    "text",
    [
        "the @mention and user@localhost are not addresses",
        "released on 2026-12-29 as version 10.4.2.1",
        "ticket 4111 1111 1111 1112 fails the card checksum",
        "order 1111111111111111 starts with a one",
        "GB82 WEST 1234 5698 7654 33 has a wrong checksum",
        "rows 100-200-300 and 12 34 56 78",
        "a local number 5550132 has no separators",
        "total 1,234,567.8901 and hash a4111111111111111",
    ],
)
def test_near_misses_are_not_counted(text: str) -> None:
    assert count([text]) == {}


def test_the_same_value_counts_once_across_passages() -> None:
    assert count(["a@b.example", "A@B.example and c@d.example"]) == {"email": 2}


@pytest.mark.parametrize("piece", ["a.", "a@a.", "1 ", "+1 ", "GB82 WEST ", "4-", "(415) "])
def test_a_hostile_text_is_read_in_reasonable_time(piece: str) -> None:
    text = piece * (400_000 // len(piece))
    start = time.monotonic()
    count([text])
    assert time.monotonic() - start < 5


@pytest.mark.parametrize("value", ["GB82 WEST 1234 5698 7654 32 | ", "4111 1111 1111 1111 | "])
def test_a_file_full_of_numbers_is_counted_in_reasonable_time(value: str) -> None:
    text = value * (3_000_000 // len(value))
    start = time.monotonic()
    assert sum(count([text]).values()) == 1
    assert time.monotonic() - start < 10

"""The schema type of a decoded JSON value, and the type that holds two of them."""

import pytest

from streamdaq.schema.utils import merge_types, type_of


@pytest.mark.parametrize(
    "value, expected",
    [
        (None, "null"),
        (True, "bool"),  # a bool is an int in Python, but never in a schema
        (1, "int"),
        (1.5, "float"),
        ("x", "str"),
        ({"k": 1}, "json"),
        ([1, 2], "json"),
    ],
)
def test_type_of(value, expected):
    assert type_of(value) == expected


@pytest.mark.parametrize(
    "a, b, expected",
    [
        ("int", "int", "int"),
        ("int", "float", "float"),
        ("float", "int", "float"),
        ("int", "str", "json"),
        ("bool", "int", "json"),
    ],
)
def test_merge_types(a, b, expected):
    assert merge_types(a, b) == expected

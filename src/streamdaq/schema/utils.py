from typing import Any


def type_of(value: Any) -> str:
    """The schema type of a decoded JSON value; `null` for None."""
    if value is None:
        return "null"
    # bool is a subclass of int, so it's checked first: a bool is never an int
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "str"
    return "json"


def merge_types(a: str, b: str) -> str:
    """The type that holds both: int and float merge into float, anything else into json."""
    if a == b:
        return a
    if {a, b} == {"int", "float"}:
        return "float"
    return "json"

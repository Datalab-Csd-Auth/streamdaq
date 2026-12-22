from typing import Any

import msgspec

from streamdaq.schema.base import SchemaContract
from streamdaq.schema.utils import type_of


def conforms(value_type: str, expected: str) -> bool:
    """`json` accepts any value, and an int is a valid float."""
    return (
        value_type == expected or expected == "json" or (expected, value_type) == ("float", "int")
    )


def issues(record: dict[str, Any], contract: SchemaContract) -> list[dict[str, Any]]:
    """Every schema issue of one record."""
    found = []
    for name, field in contract.fields.items():
        if name not in record:
            if field.required:
                found.append({"field": name, "kind": "missing"})
            continue
        value_type = type_of(record[name])
        if value_type == "null":
            if not field.nullable:
                found.append({"field": name, "kind": "null_not_allowed"})
        elif not conforms(value_type, field.type):
            found.append(
                {"field": name, "kind": "type_mismatch", "expected": field.type, "got": value_type}
            )
    found.extend(
        {"field": name, "kind": "unexpected", "got": type_of(value)}
        for name, value in record.items()
        if name not in contract.fields
    )
    return found


def decode_native(data: str | bytes) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """A native message as its record, or the issue that stops it from being one."""
    # msgspec parses about 6x faster than `json.loads`; every message goes through here
    try:
        message = msgspec.json.decode(data)
    except msgspec.DecodeError:
        return None, [{"kind": "malformed"}]
    if not isinstance(message, dict):
        return None, [{"kind": "not_an_object"}]
    return message, []

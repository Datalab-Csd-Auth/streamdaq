from typing import Any


def evb_row_to_record(fields: list[str], row: list[Any], tags: dict[str, str]) -> dict[str, Any]:
    """One flat, name-keyed record from an EVB measurement's fields, one values row and tags."""
    return {**dict(zip(fields, row)), **tags}

from collections.abc import Callable
from typing import Any

import msgspec

# A decoder turns one raw compact message into its flat records
DECODER_REGISTRY: dict[str, Callable[[str | bytes], list[dict[str, Any]]]] = {}


def decode_evb(data: str | bytes) -> list[dict[str, Any]]:
    """An EVB message as one record per values row: its fields by name, plus its tags."""
    records = []
    for measurement in msgspec.json.decode(data)["measurements"]:
        # Keys are matched loosely, so "Fields" and " fields" both work
        measurement = {key.strip().lower(): value for key, value in measurement.items()}
        tags = measurement.get("tags") or {}
        for values in measurement["values"]:
            records.append({**dict(zip(measurement["fields"], values)), **tags})
    return records


DECODER_REGISTRY["evb"] = decode_evb

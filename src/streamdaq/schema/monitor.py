from collections.abc import Callable, Iterable
from typing import Any

import pathway as pw

from streamdaq.io.sources.base import BaseSource
from streamdaq.schema.base import SchemaContract
from streamdaq.schema.check import SchemaCheck
from streamdaq.schema.evolution import Evolver
from streamdaq.schema.throttle import Throttle
from streamdaq.schema.validate import decode_native, issues


def monitor(
    source: BaseSource,
    check: SchemaCheck,
    on_evolve: Callable[[SchemaContract], None] | None = None,
    column_users: Iterable[Any] = (),
) -> tuple[pw.Table, pw.Table]:
    """The source's records split by its schema: the valid ones as typed rows, for the checks,
    and one alert row (issues, plus raw with include_raw) per nonconforming record.

    Pathway would drop a nonconforming record before anyone sees it, so the messages are read
    untyped and checked here.
    """
    contract = source.contract
    decoder = source.decoder
    throttle = Throttle(check)
    # Only a task that may evolve gets `on_evolve`, which receives the next contract
    evolver = Evolver(check, contract, column_users) if on_evolve else None

    def decode(data: str | bytes) -> list[tuple[dict[str, Any] | None, list[dict[str, Any]]]]:
        """Each record of one message, with its issues; `None` when there is no record."""
        if decoder is None:
            record, found = decode_native(data)
            return [(record, found if record is None else issues(record, contract))]
        try:
            records = decoder(data)
        except Exception:
            return [(None, [{"kind": "malformed"}])]
        return [(record, issues(record, contract)) for record in records]

    # Not deterministic: the throttle counts every call, so Pathway must not cache or re-run it
    @pw.udf(deterministic=False)
    def split(data: str | bytes) -> list[pw.Json]:
        entries = []
        for record, found in decode(data):
            if evolver is not None:
                evolved = evolver.observe(record, found)
                if evolved is not None:
                    on_evolve(evolved)
            if not found:
                entries.append({"record": record})
                continue
            kept = throttle.alert(found)
            # Every issue throttled means no alert at all
            if kept:
                raw = record if record is not None else _decode_non_json(data)
                entries.append({"issues": kept, "raw": raw})
        return [pw.Json(entry) for entry in entries]

    entries = source.read_untyped().select(entry=split(pw.this.data)).flatten(pw.this.entry)

    valid = entries.filter(pw.this.entry.get("record").is_not_none()).select(
        **contract._from_json(pw.this.entry["record"])
    )
    raw = {"raw": pw.this.entry["raw"]} if check.include_raw else {}
    alerts = entries.filter(pw.this.entry.get("issues").is_not_none()).select(
        issues=pw.this.entry["issues"], **raw
    )
    return valid, alerts


def _decode_non_json(data: str | bytes) -> str:
    # A message that isn't JSON is kept as text, so the alert can still show it
    return data.decode(errors="replace") if isinstance(data, bytes) else data

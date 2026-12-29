import multiprocessing
import time
from queue import Empty
from typing import Any

import dill
import pathway as pw

from streamdaq.orchestration.utils import gracefully_kill, load_additional_files
from streamdaq.schema.base import SchemaContract, SchemaField
from streamdaq.schema.utils import merge_types, type_of
from streamdaq.schema.validate import decode_native


def infer_contract(records: list[dict[str, Any]]) -> SchemaContract:
    """The schema that every sample conforms to.

    A field is required only if every sample has it, and nullable if any sample has it null.
    Types merge with `merge_types`; a field that is only ever null is `json`.
    """
    seen: dict[str, int] = {}
    types: dict[str, str] = {}
    nullable: set[str] = set()
    for record in records:
        for name, value in record.items():
            seen[name] = seen.get(name, 0) + 1
            value_type = type_of(value)
            if value_type == "null":
                nullable.add(name)
            elif name in types:
                types[name] = merge_types(types[name], value_type)
            else:
                types[name] = value_type
    fields = {
        name: SchemaField(
            type=types.get(name, "json"), required=count == len(records), nullable=name in nullable
        )
        for name, count in seen.items()
    }
    return SchemaContract(fields=fields)


def sample_records(
    source, sample_size: int, timeout_seconds: int, files_path: str | None = None
) -> list[dict[str, Any]]:
    """Up to `sample_size` valid records from the source, read within `timeout_seconds`.

    The source is read in a child process, so its Pathway run stays out of the task's graph.
    """
    queue = multiprocessing.Queue()
    process = multiprocessing.Process(
        target=_sample_worker, args=(queue, dill.dumps(source), files_path)
    )
    process.start()

    records: list[dict[str, Any]] = []
    deadline = time.monotonic() + timeout_seconds
    try:
        while len(records) < sample_size and time.monotonic() < deadline:
            try:
                records.append(queue.get(timeout=0.1))
            except Empty:
                # A finite input (a static file) can end before the sample is full
                if not process.is_alive() and queue.empty():
                    break
    finally:
        gracefully_kill(process, timeout_seconds=3)

    if not records:
        raise TimeoutError(
            f"No valid record arrived from the '{source.source_type}' input within "
            f"{timeout_seconds}s, so its schema can't be inferred. Make sure it is sending data, "
            "or increase `infer_schema.timeout_seconds`."
        )
    return records


def _sample_worker(
    queue: multiprocessing.Queue, source_payload: bytes, files_path: str | None
) -> None:  # pragma: no cover (runs in a child process)
    # Custom decoders and sources live in the user's files, so they're loaded before unpickling
    if files_path:
        load_additional_files(files_path)
    source = dill.loads(source_payload)

    def on_change(key: pw.Pointer, row: dict, time: int, is_addition: bool) -> None:
        for record in _decode(source, row["data"]):
            queue.put(record)

    pw.io.subscribe(source.read_untyped(), on_change)
    pw.run(monitoring_level=pw.MonitoringLevel.NONE, default_logging=False)


def _decode(source, data: str | bytes) -> list[dict[str, Any]]:
    """The valid records of one message; an invalid message has none, and is skipped."""
    if source.decoder is None:
        record, _ = decode_native(data)
        return [] if record is None else [record]
    try:
        return [record for record in source.decoder(data) if isinstance(record, dict)]
    except Exception:
        return []

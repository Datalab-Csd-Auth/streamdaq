import multiprocessing
import time
from collections.abc import Callable
from queue import Empty as EmptyQueueException
from typing import Any

import dill
import msgspec
import pathway as pw
from pydantic import ValidationError

from streamdaq.orchestration.utils import gracefully_kill, load_additional_files
from streamdaq.schema.contract import SchemaContract
from streamdaq.schema.evb.definitions import EVBKeyNames, _EVBMeasurement
from streamdaq.schema.evb.wrangling import evb_row_to_record

_POLL_SECONDS = 0.5


def _plain(value: Any) -> Any:
    if isinstance(value, pw.Json):
        return value.value
    if isinstance(value, (tuple, list)):
        return [_plain(element) for element in value]
    return value


def _sniff_worker(
    queue: multiprocessing.Queue,
    get_table_function_payload: bytes,
    files_path: str | None = None,
) -> None:  # pragma: no cover (runs in child process — coverage.py cannot track)
    """Child process running Pathway that sends every row it reads to the parent."""
    if files_path:
        load_additional_files(files_path)

    get_table_function = dill.loads(get_table_function_payload)

    def on_change(key: pw.Pointer, row: dict, time: int, is_addition: bool) -> None:
        if is_addition:
            queue.put({name: _plain(value) for name, value in row.items()})

    table = get_table_function()
    pw.io.subscribe(table, on_change)
    pw.run(monitoring_level=pw.MonitoringLevel.NONE, default_logging=False)


def json_records(samples: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Records from rows read untyped (a raw ``data`` column). Malformed rows are skipped."""
    records = []
    for sample in samples:
        try:
            record = msgspec.json.decode(sample["data"])
        except msgspec.DecodeError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def evb_records(samples: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Flat records from EVB rows, read raw or with ``EVBSchema``. Invalid ones are skipped."""
    records = []
    for sample in samples:
        measurements = sample.get(EVBKeyNames.MEASUREMENTS)
        if measurements is None:
            try:
                measurements = msgspec.json.decode(sample["data"]).get(EVBKeyNames.MEASUREMENTS, [])
            except (msgspec.DecodeError, AttributeError):
                continue
        for measurement in measurements:
            try:
                evb = _EVBMeasurement.model_validate(measurement)
            except (ValidationError, IndexError):
                continue
            for row in evb.values:
                records.append(evb_row_to_record(evb.fields, row, evb.tags))
    return records


def discover_schema(
    *,
    get_table_function: Callable[[], pw.Table],
    to_records: Callable[[list[dict[str, Any]]], list[dict[str, Any]]],
    first_n: int,
    timeout_seconds: int = 20,
    graceful_wait_seconds: int = 3,
    files_path: str | None = None,
) -> SchemaContract:
    """Infers a contract from the first ``first_n`` valid records, read in a separate Pathway
    process.

    Invalid rows are skipped. When the timeout passes first, the records collected so far are
    used; with none, a ``TimeoutError`` is raised.
    """
    queue = multiprocessing.Queue()
    sniffer_process = multiprocessing.Process(
        target=_sniff_worker, args=(queue, dill.dumps(get_table_function), files_path)
    )
    sniffer_process.start()

    records = []
    deadline = time.monotonic() + timeout_seconds
    try:
        while len(records) < first_n and time.monotonic() < deadline:
            try:
                sample = queue.get(timeout=_POLL_SECONDS)
            except EmptyQueueException:
                # a finished static source sends nothing more
                if not sniffer_process.is_alive():
                    break
                continue
            records.extend(to_records([sample]))
    finally:
        gracefully_kill(sniffer_process, graceful_wait_seconds)

    if not records:
        raise TimeoutError(
            f"The schema sniffer found no valid record within {timeout_seconds=}. "
            "Make sure the source is sending data and/or increase the timeout."
        )
    return SchemaContract.from_records(records[:first_n])

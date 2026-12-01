import time
from multiprocessing.queues import Queue
from typing import Annotated, Any

import msgspec
import pathway as pw
from pydantic import ValidationError

from streamdaq.logging.utils import get_logger
from streamdaq.schema.config import SchemaConfig
from streamdaq.schema.contract import (
    INT_MAX,
    INT_MIN,
    FieldSpec,
    SchemaContract,
    conforms,
    value_type,
)
from streamdaq.schema.evb.definitions import _EVBMeasurement
from streamdaq.schema.evb.wrangling import evb_row_to_record
from streamdaq.utils.picklable import Lambda

logger = get_logger(__name__)

_TUPLE = "_tuple"
_ALERT = "_alert"

_MSGSPEC_TYPES: dict[str, Any] = {
    "int": Annotated[int, msgspec.Meta(ge=INT_MIN, le=INT_MAX)],
    "float": float,
    "str": str,
    "bool": bool,
    "json": Any,
}
_PATHWAY_TYPES: dict[str, Any] = {
    "int": int,
    "float": float,
    "str": str,
    "bool": bool,
    "json": pw.Json,
}


# ============== Detailed check (only records the fast check rejected) ==============
def validate_record(record: dict[str, Any], contract: SchemaContract) -> list[dict[str, Any]]:
    """The schema issues of one decoded record. Fields are compared by name, never by position."""
    issues = []
    for name, field in contract.fields.items():
        if name not in record:
            if field.required:
                issues.append({"field": name, "kind": "missing"})
            continue
        value = record[name]
        if value is None:
            if not field.nullable:
                issues.append({"field": name, "kind": "null_not_allowed"})
            continue
        if not conforms(value, field.type):
            issues.append(
                {
                    "field": name,
                    "kind": "type_mismatch",
                    "expected": field.type,
                    "got": value_type(value),
                }
            )
    for name, value in record.items():
        if name not in contract.fields:
            issues.append({"field": name, "kind": "unexpected", "got": value_type(value)})
    return issues


# ============== Evolution evidence ==============
class ViolationReporter:
    """Collects the worker's violations of the kinds that can evolve, for the Session's counters.

    For "missing", it also reports a reset when a field with an open streak arrives again.
    """

    def __init__(self, kinds: set[str], contract_version: int, time_column: str | None):
        self.kinds = kinds
        self.contract_version = contract_version
        self.time_column = time_column
        self.messages: list[dict[str, Any]] = []
        self.open_streaks: set[str] = set()

    def valid(self) -> None:
        # A valid record has every required field, so every "missing" streak ends
        if self.open_streaks:
            self._end_streaks(self.open_streaks)

    def report(self, issues: list[dict[str, Any]], record: dict[str, Any]) -> None:
        self._end_streaks({name for name in self.open_streaks if name in record})
        event_time = record.get(self.time_column) if self.time_column else None
        if not isinstance(event_time, int):
            event_time = int(time.time() * 1000)
        for issue in issues:
            kind = issue["kind"]
            if kind not in self.kinds:
                continue
            observed = issue.get("got")
            if kind == "unexpected" and observed is None:
                observed = "null"
            if observed == "bigint":
                # not a contract type, so it never evolves
                continue
            if kind == "missing":
                self.open_streaks.add(issue["field"])
            self.messages.append(
                {
                    "kind": kind,
                    "field": issue["field"],
                    "observed": observed,
                    "event_time": event_time,
                    "version": self.contract_version,
                }
            )

    def flush(self, queue: Queue) -> None:
        if self.messages:
            messages, self.messages = self.messages, []
            queue.put(messages)

    def _end_streaks(self, names: set[str]) -> None:
        for name in names:
            self.messages.append(
                {"kind": "missing", "field": name, "reset": True, "version": self.contract_version}
            )
        self.open_streaks -= names


# ============== The validation UDF ==============
def _record_struct(
    contract: SchemaContract, ignore_unexpected: bool = False
) -> type[msgspec.Struct]:
    """A msgspec struct that accepts exactly the records that conform to the contract."""
    fields = []
    rename = {}
    for index, (name, spec) in enumerate(contract.fields.items()):
        # positional attribute names, because field names needn't be Python identifiers
        attribute = f"f{index}"
        rename[attribute] = name
        field_type = _MSGSPEC_TYPES[spec.type]
        if spec.nullable:
            field_type = field_type | None
        if spec.required:
            fields.append((attribute, field_type))
        else:
            # UNSET keeps a missing field apart from a null one
            fields.append((attribute, field_type | msgspec.UnsetType, msgspec.UNSET))
    return msgspec.defstruct(
        "Record",
        fields,
        kw_only=True,
        forbid_unknown_fields=not ignore_unexpected,
        rename=rename,
    )


def _tuple_type(contract: SchemaContract) -> Any:
    """One optional element per contract field, plus the encoded alert body of a bad record."""
    elements = [_PATHWAY_TYPES[spec.type] | None for spec in contract.fields.values()]
    return tuple[(*elements, str | None)]


def _as_text(data: bytes | str) -> str:
    return data.decode("utf-8", errors="replace") if isinstance(data, bytes) else data


def _to_pathway(value: Any, spec: FieldSpec) -> Any:
    if value is None or value is msgspec.UNSET:
        return None
    if spec.type == "json":
        return pw.Json(value)
    if spec.type == "float":
        return float(value)
    return value


class _RecordChecker:
    """Checks records against the contract: msgspec's typed decoding first, then the detailed
    check only for the records it rejects."""

    def __init__(
        self,
        contract: SchemaContract,
        *,
        time_column: str | None,
        include_raw: bool,
        reporter: ViolationReporter | None,
        ignore_unexpected: bool = False,
    ):
        self.contract = contract
        self.specs = list(contract.fields.values())
        self.time_column = time_column
        self.include_raw = include_raw
        self.reporter = reporter
        self.struct = _record_struct(contract, ignore_unexpected)
        self.decoder = msgspec.json.Decoder(self.struct)
        self.bad_padding = (None,) * len(self.specs)
        # msgspec's Any accepts null, so these fields need their own check
        self.non_nullable_json = [
            index
            for index, spec in enumerate(self.specs)
            if spec.type == "json" and not spec.nullable
        ]
        self.json_fields = [index for index, spec in enumerate(self.specs) if spec.type == "json"]
        self.warned = False

    def check_data(self, data: bytes | str) -> tuple:
        try:
            values = msgspec.structs.astuple(self.decoder.decode(data))
        # ValidationError first, because it is a subclass of DecodeError
        except msgspec.ValidationError:
            return self.check_detailed(msgspec.json.decode(data))
        except msgspec.DecodeError as error:
            return self.bad([{"kind": "malformed", "error": str(error)}], _as_text(data))
        if any(values[index] is None for index in self.non_nullable_json):
            return self.check_detailed(msgspec.json.decode(data))
        return self.valid(values)

    def check_record(self, record: dict[str, Any]) -> tuple:
        try:
            values = msgspec.structs.astuple(msgspec.convert(record, self.struct))
        except msgspec.ValidationError:
            return self.check_detailed(record)
        if any(values[index] is None for index in self.non_nullable_json):
            return self.check_detailed(record)
        return self.valid(values)

    def valid(self, values: tuple) -> tuple:
        if self.reporter is not None:
            self.reporter.valid()
        values = [None if value is msgspec.UNSET else value for value in values]
        for index in self.json_fields:
            if values[index] is not None:
                values[index] = pw.Json(values[index])
        return (*values, None)

    def check_detailed(self, record: Any) -> tuple:
        if not isinstance(record, dict):
            return self.bad([{"kind": "not_an_object"}], record)
        issues = validate_record(record, self.contract)
        if self.reporter is not None:
            self.reporter.report(issues, record)
        if issues:
            event_time = record.get(self.time_column) if self.time_column else None
            return self.bad(issues, record, event_time)
        # The two checks disagree; keep the record rather than drop it silently
        if not self.warned:
            self.warned = True
            logger.warning(
                "A record rejected by msgspec passed the detailed schema check; it is kept as "
                f"valid. Record: {record}"
            )
        names = self.contract.fields
        return (*(_to_pathway(record.get(name), spec) for name, spec in names.items()), None)

    def bad(self, issues: list[dict[str, Any]], raw: Any, event_time: Any = None) -> tuple:
        raw = raw if self.include_raw else None
        body = {"issues": issues, "event_time": event_time, "raw": raw}
        return (*self.bad_padding, msgspec.json.encode(body).decode())


def _check_evb_measurement(measurement: Any, checker: _RecordChecker) -> list[tuple]:
    if isinstance(measurement, dict):
        measurement = {str(key).strip().lower(): value for key, value in measurement.items()}
    try:
        fields, rows = measurement["fields"], measurement["values"]
        # rows with the wrong number of values are reported one by one, as length mismatches
        structural = {**measurement, "values": [row for row in rows if len(row) == len(fields)]}
        _EVBMeasurement.model_validate(structural)
    except (TypeError, KeyError, IndexError, ValidationError) as error:
        return [checker.bad([{"kind": "evb_structure", "error": str(error)}], measurement)]

    results = []
    tags = measurement.get("tags", {})
    for row in rows:
        if len(row) != len(fields):
            issues = [{"kind": "length_mismatch", "expected": len(fields), "got": len(row)}]
            results.append(checker.bad(issues, row))
            continue
        results.append(checker.check_record(evb_row_to_record(fields, row, tags)))
    return results


def make_check(checker: _RecordChecker, evb: bool):
    if not evb:
        return Lambda(checker.check_data)

    def check_evb(data: bytes | str) -> list[tuple]:
        try:
            message = msgspec.json.decode(data)
        except msgspec.DecodeError as error:
            return [checker.bad([{"kind": "malformed", "error": str(error)}], _as_text(data))]
        measurements = message.get("measurements") if isinstance(message, dict) else None
        if not isinstance(measurements, list):
            issues = [{"kind": "evb_structure", "error": "'measurements' must be a list."}]
            return [checker.bad(issues, message)]
        results = []
        for measurement in measurements:
            results.extend(_check_evb_measurement(measurement, checker))
        return results

    return Lambda(check_evb)


# ============== Alerts ==============
def make_alert_body(schema_config: SchemaConfig):
    """Turns a bad record's encoded body into its alert, leaving out the issues whose
    ``how_many`` is exhausted. Returns None when every issue is left out."""
    counts: dict[tuple[str, str | None], int] = {}
    periods_start: dict[str, float] = {}

    def alert_body(encoded: str) -> pw.Json | None:
        body = msgspec.json.decode(encoded)
        issues = []
        for issue in body["issues"]:
            kind = issue["kind"]
            alert = schema_config.violation(kind).alert
            if alert is False:
                continue
            if alert.how_many:
                if isinstance(alert.reset, dict):
                    now = time.monotonic()
                    if now - periods_start.setdefault(kind, now) >= alert.reset["every_seconds"]:
                        periods_start[kind] = now
                        for key in [key for key in counts if key[0] == kind]:
                            del counts[key]
                # counted per kind and field (per kind for the issues without a field)
                key = (kind, issue.get("field"))
                if counts.get(key, 0) >= alert.how_many:
                    continue
                counts[key] = counts.get(key, 0) + 1
            issues.append(issue)
        if not issues:
            return None
        return pw.Json({**body, "issues": issues})

    return Lambda(alert_body)


def build_alerts(
    alert_bodies: pw.Table,
    *,
    task_name: str | None,
    task_version: int,
    contract_version: int,
    include_raw: bool,
) -> pw.Table:
    raw = {"raw": pw.this[_ALERT]["raw"]} if include_raw else {}
    # `event_time` instead of `time`, because Pathway writers add their own `time` column
    return alert_bodies.select(
        task=task_name,
        task_version=task_version,
        contract_version=contract_version,
        event_time=pw.this[_ALERT]["event_time"],
        issues=pw.this[_ALERT]["issues"],
        **raw,
    )


# ============== Split ==============
def split(
    table: pw.Table,
    contract: SchemaContract,
    schema_config: SchemaConfig,
    *,
    evb: bool,
    time_column: str | None,
    reporter: ViolationReporter | None,
    ignore_unexpected: bool = False,
) -> tuple[pw.Table, pw.Table, pw.Table]:
    """Validates the raw ``data`` column and splits the valid rows, as typed columns, from the
    alert bodies. Also returns the checked table, which carries every record.

    With ``ignore_unexpected``, fields outside the contract are dropped instead of making the
    record invalid."""
    checker = _RecordChecker(
        contract,
        time_column=time_column,
        include_raw=schema_config.include_raw,
        reporter=reporter,
        ignore_unexpected=ignore_unexpected,
    )
    check = make_check(checker, evb)
    tuple_type = _tuple_type(contract)
    if evb:
        checked = table.select(
            **{_TUPLE: pw.apply_with_type(check, list[tuple_type], pw.this.data)}
        ).flatten(pw.this[_TUPLE])
    else:
        checked = table.select(**{_TUPLE: pw.apply_with_type(check, tuple_type, pw.this.data)})

    body = pw.this[_TUPLE][len(contract.fields)]
    valid = checked.filter(body.is_none()).select(
        **{
            name: (
                pw.unwrap(pw.this[_TUPLE][index])
                if spec.required and not spec.nullable
                else pw.this[_TUPLE][index]
            )
            for index, (name, spec) in enumerate(contract.fields.items())
        }
    )
    alert_body = make_alert_body(schema_config)
    alert_bodies = (
        checked.filter(body.is_not_none())
        .select(**{_ALERT: pw.apply_with_type(alert_body, pw.Json | None, pw.unwrap(body))})
        .filter(pw.this[_ALERT].is_not_none())
        .select(**{_ALERT: pw.unwrap(pw.this[_ALERT])})
    )
    return valid, alert_bodies, checked

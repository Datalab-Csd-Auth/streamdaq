"""`monitor` splits raw messages into valid typed rows and throttled alert rows."""

import json

import pathway as pw

from streamdaq.io.sources.base import BaseSource
from streamdaq.schema.check import SchemaCheck
from streamdaq.schema.monitor import monitor

_SCHEMA = {
    "ts": {"type": "int", "required": True, "nullable": False},
    "t": {"type": "float", "required": True, "nullable": False},
}


class _RawSource(BaseSource):
    """Reads the given messages untyped, as a connector with ``format="raw"`` would."""

    def __init__(self, messages: list[str], **params) -> None:
        super().__init__({"schema": _SCHEMA, **params})
        self.messages = messages

    def read_typed(self, schema=None) -> pw.Table:
        raise AssertionError("monitoring reads raw messages")

    def read_untyped(self) -> pw.Table:
        rows = [(message,) for message in self.messages]
        return pw.debug.table_from_rows(pw.schema_from_types(data=str), rows)


def _alerts(source: BaseSource, check: SchemaCheck | None = None) -> list[dict]:
    # Each call builds its own Throttle, so the counts of one table don't leak into the other
    _, alerts = monitor(source, check or SchemaCheck())
    columns = pw.debug.table_to_dicts(alerts)[1]
    rows = [{name: columns[name][key].value for name in columns} for key in columns["issues"]]
    return sorted(rows, key=str)


class TestNative:
    MESSAGES = ['{"ts": 1, "t": 2}', '{"ts": 2, "t": "hot"}', "{bad", "[1]"]

    def test_valid_records_become_typed_rows(self):
        valid, _ = monitor(_RawSource(self.MESSAGES), SchemaCheck())
        assert valid.schema.typehints() == {"ts": int, "t": float}
        assert pw.debug.table_to_pandas(valid).to_dict("records") == [{"ts": 1, "t": 2.0}]

    def test_every_other_message_becomes_an_alert(self):
        assert _alerts(_RawSource(self.MESSAGES)) == sorted(
            [
                {
                    "issues": [
                        {"field": "t", "kind": "type_mismatch", "expected": "float", "got": "str"}
                    ]
                },
                {"issues": [{"kind": "malformed"}]},
                {"issues": [{"kind": "not_an_object"}]},
            ],
            key=str,
        )

    def test_include_raw_adds_the_record_or_the_text(self):
        alerts = _alerts(_RawSource(['{"ts": "x", "t": 1}', "{bad"]), SchemaCheck(include_raw=True))
        assert [alert["raw"] for alert in alerts] == sorted([{"ts": "x", "t": 1}, "{bad"], key=str)

    def test_a_fully_throttled_record_produces_no_alert(self):
        check = SchemaCheck(on_violations={"on_malformed": {"alert": {"how_many": 1}}})
        assert _alerts(_RawSource(["{bad1", "{bad2", "{bad3"]), check) == [
            {"issues": [{"kind": "malformed"}]}
        ]


class TestCompact:
    def test_the_decoder_records_are_checked_one_by_one(self):
        message = {"measurements": [{"fields": ["ts", "t"], "values": [[1, 2.5], [2, "hot"]]}]}
        source = _RawSource([json.dumps(message)], data_type="compact", decoder="evb")
        valid, _ = monitor(source, SchemaCheck())
        assert pw.debug.table_to_pandas(valid).to_dict("records") == [{"ts": 1, "t": 2.5}]
        assert _alerts(source) == [
            {"issues": [{"field": "t", "kind": "type_mismatch", "expected": "float", "got": "str"}]}
        ]

    def test_a_message_the_decoder_cannot_read_is_malformed(self):
        source = _RawSource(['{"no_measurements": []}'], data_type="compact", decoder="evb")
        assert _alerts(source) == [{"issues": [{"kind": "malformed"}]}]


class TestEvolution:
    CHECK = SchemaCheck(
        on_violations={"on_unexpected": {"evolve": {"after_n": 2, "policies": [{}]}}}
    )
    MESSAGES = ['{"ts": 1, "t": 2, "new": 1}'] * 3

    def test_the_evolved_contract_is_reported_once(self):
        evolved = []
        _, alerts = monitor(_RawSource(self.MESSAGES), self.CHECK, evolved.append)
        pw.debug.table_to_dicts(alerts)
        assert [(contract.version, list(contract.fields)) for contract in evolved] == [
            (2, ["ts", "t", "new"])
        ]

    def test_an_evolving_violation_still_alerts(self):
        # Without `on_evolve` nothing evolves either, as in a Python session
        assert len(_alerts(_RawSource(self.MESSAGES), self.CHECK)) == 3

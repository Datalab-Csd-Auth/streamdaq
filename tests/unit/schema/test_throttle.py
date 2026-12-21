"""`Throttle` keeps the first `how_many` issues of each kind and field, and drops the rest."""

from unittest.mock import patch

from streamdaq.schema.check import SchemaCheck
from streamdaq.schema.throttle import Throttle


def _throttle(**on_violations) -> Throttle:
    return Throttle(SchemaCheck(on_violations=on_violations))


def _mismatch(field: str) -> dict:
    return {"field": field, "kind": "type_mismatch", "expected": "float", "got": "str"}


def test_how_many_zero_alerts_every_issue():
    throttle = _throttle()
    assert all(throttle.alert([_mismatch("t")]) == [_mismatch("t")] for _ in range(5))


def test_how_many_is_counted_per_kind_and_field():
    throttle = _throttle(on_type_mismatch={"alert": {"how_many": 2}})
    assert [len(throttle.alert([_mismatch("t")])) for _ in range(3)] == [1, 1, 0]
    # Another field has its own count
    assert throttle.alert([_mismatch("h")]) == [_mismatch("h")]


def test_a_kind_without_a_field_is_counted_per_kind():
    throttle = _throttle(on_malformed={"alert": {"how_many": 1}})
    assert throttle.alert([{"kind": "malformed"}]) == [{"kind": "malformed"}]
    assert throttle.alert([{"kind": "malformed"}]) == []


def test_only_the_throttled_issues_of_a_record_are_dropped():
    throttle = _throttle(on_type_mismatch={"alert": {"how_many": 1}})
    record_issues = [{"field": "ts", "kind": "missing"}, _mismatch("t")]
    assert throttle.alert(record_issues) == record_issues
    assert throttle.alert(record_issues) == [{"field": "ts", "kind": "missing"}]


def test_alert_false_drops_the_kind():
    throttle = _throttle(on_null_not_allowed={"alert": False})
    assert throttle.alert([{"field": "t", "kind": "null_not_allowed"}]) == []


def test_every_seconds_starts_the_count_over():
    throttle = _throttle(on_malformed={"alert": {"how_many": 1, "reset": {"every_seconds": 60}}})
    with patch("streamdaq.schema.throttle.time.monotonic", side_effect=[0, 10, 61, 70]):
        kept = [len(throttle.alert([{"kind": "malformed"}])) for _ in range(4)]
    assert kept == [1, 0, 1, 0]

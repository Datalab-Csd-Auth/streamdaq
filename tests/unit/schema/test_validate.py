"""`issues` lists every way a record breaks the contract; `decode_native` parses one message."""

import pytest

from streamdaq.schema.base import SchemaContract
from streamdaq.schema.validate import conforms, decode_native, issues

_CONTRACT = SchemaContract.from_params(
    {
        "ts": {"type": "int", "required": True, "nullable": False},
        "t": {"type": "float", "required": True, "nullable": False},
        "note": {"type": "str", "required": False, "nullable": True},
        "meta": {"type": "json", "required": False, "nullable": False},
    }
)


@pytest.mark.parametrize(
    "value_type, expected, result",
    [
        ("int", "int", True),
        ("int", "float", True),  # an int is a valid float
        ("float", "int", False),
        ("str", "json", True),  # json accepts anything
        ("bool", "int", False),
    ],
)
def test_conforms(value_type, expected, result):
    assert conforms(value_type, expected) is result


class TestIssues:
    def test_a_conforming_record_has_none(self):
        assert issues({"ts": 1, "t": 2, "note": None, "meta": [1]}, _CONTRACT) == []

    def test_an_absent_optional_field_is_not_an_issue(self):
        assert issues({"ts": 1, "t": 2.0}, _CONTRACT) == []

    @pytest.mark.parametrize(
        "record, issue",
        [
            ({"t": 2.0}, {"field": "ts", "kind": "missing"}),
            ({"ts": 1, "t": None}, {"field": "t", "kind": "null_not_allowed"}),
            (
                {"ts": True, "t": 2.0},
                {"field": "ts", "kind": "type_mismatch", "expected": "int", "got": "bool"},
            ),
            (
                {"ts": 1, "t": 2.0, "extra": 1},
                {"field": "extra", "kind": "unexpected", "got": "int"},
            ),
        ],
    )
    def test_each_kind(self, record, issue):
        assert issues(record, _CONTRACT) == [issue]

    def test_every_issue_is_listed_not_only_the_first(self):
        found = issues({"t": "x", "extra": 1}, _CONTRACT)
        assert [issue["kind"] for issue in found] == ["missing", "type_mismatch", "unexpected"]


class TestDecodeNative:
    @pytest.mark.parametrize("data", ['{"ts": 1}', b'{"ts": 1}'])
    def test_an_object_becomes_its_record(self, data):
        assert decode_native(data) == ({"ts": 1}, [])

    @pytest.mark.parametrize("data", ["{bad", b"\xff", ""])
    def test_invalid_json_is_malformed(self, data):
        assert decode_native(data) == (None, [{"kind": "malformed"}])

    @pytest.mark.parametrize("data", ["[1]", "1", '"x"'])
    def test_json_that_is_not_an_object_is_reported(self, data):
        assert decode_native(data) == (None, [{"kind": "not_an_object"}])

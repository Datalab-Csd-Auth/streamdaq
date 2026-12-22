"""`Evolver` counts violations and decides, with the policies, when the contract evolves."""

import dataclasses

import pytest

from streamdaq.schema.base import SchemaContract, SchemaField
from streamdaq.schema.check import SchemaCheck
from streamdaq.schema.evolution import Evolver
from streamdaq.schema.validate import issues

_CONTRACT = SchemaContract(
    fields={
        name: SchemaField(type="int", required=True, nullable=False) for name in ("temp", "debug")
    }
)
_VALID = {"temp": 1, "debug": 1}
_NO_DEBUG = {"temp": 1}


@dataclasses.dataclass
class _Check:
    column: str | None = None
    other_column: str | None = None
    columns: list[str] = dataclasses.field(default_factory=list)


def _evolver(kind: str, after_n: int = 1, policies=({},), column_users=()) -> Evolver:
    evolve = {"after_n": after_n, "policies": list(policies)}
    check = SchemaCheck(on_violations={f"on_{kind}": {"evolve": evolve}})
    return Evolver(check, _CONTRACT, column_users)


def _observe(evolver: Evolver, *records: dict) -> list[SchemaContract | None]:
    return [evolver.observe(record, issues(record, _CONTRACT)) for record in records]


class TestCounting:
    def test_it_evolves_at_the_nth_violation_and_only_once(self):
        record = {**_VALID, "new": 1}
        evolved = _observe(_evolver("unexpected", after_n=3), *[record] * 5)
        assert [contract is not None for contract in evolved] == [False, False, True, False, False]
        assert evolved[2].version == 2

    def test_valid_records_do_not_reset_the_count(self):
        record = {**_VALID, "new": 1}
        assert _observe(_evolver("unexpected", after_n=2), record, _VALID, record)[-1] is not None

    def test_fields_are_counted_separately(self):
        records = [{**_VALID, "a": 1}, {**_VALID, "b": 1}]
        assert _observe(_evolver("unexpected", after_n=2), *records) == [None, None]

    def test_missing_counts_only_consecutive_records(self):
        evolver = _evolver("missing", after_n=2)
        assert _observe(evolver, _NO_DEBUG, _VALID, _NO_DEBUG) == [None, None, None]
        assert _observe(evolver, _NO_DEBUG)[0] is not None

    def test_a_message_without_a_record_does_not_reset_the_missing_count(self):
        evolver = _evolver("missing", after_n=2)
        _observe(evolver, _NO_DEBUG)
        assert evolver.observe(None, [{"kind": "malformed"}]) is None
        assert _observe(evolver, _NO_DEBUG)[0] is not None

    def test_a_kind_without_evolve_never_evolves(self):
        assert _observe(_evolver("missing"), {**_VALID, "new": 1}) == [None]


class TestChanges:
    def test_a_missing_field_is_dropped(self):
        assert list(_observe(_evolver("missing"), _NO_DEBUG)[0].fields) == ["temp"]

    @pytest.mark.parametrize(
        "values, expected_type, nullable",
        [
            ([1, 2], "int", False),
            ([1, 2.5], "float", False),
            ([1, "x"], "json", False),
            ([1, None], "int", True),
            ([None, None], "json", True),  # its type was never seen
        ],
    )
    def test_an_unexpected_field_is_added_as_optional(self, values, expected_type, nullable):
        records = [{**_VALID, "new": value} for value in values]
        evolved = _observe(_evolver("unexpected", after_n=2), *records)[-1]
        assert evolved.fields == {
            **_CONTRACT.fields,
            "new": SchemaField(type=expected_type, required=False, nullable=nullable),
        }

    @pytest.mark.parametrize("value, expected_type", [(1.5, "float"), ("x", "json")])
    def test_a_mismatched_type_merges_with_the_old_one(self, value, expected_type):
        evolved = _observe(_evolver("type_mismatch"), {**_VALID, "debug": value})[0]
        assert evolved.fields["debug"] == SchemaField(
            type=expected_type, required=True, nullable=False
        )

    def test_one_record_can_change_several_fields(self):
        evolved = _observe(_evolver("unexpected"), {**_VALID, "a": 1, "b": "x"})[0]
        assert list(evolved.fields) == ["temp", "debug", "a", "b"]
        assert evolved.version == 2


class TestPolicies:
    def test_no_matching_policy_means_no_evolution(self):
        evolver = _evolver("unexpected", policies=[{"field": "sensor_.*"}])
        assert _observe(evolver, {**_VALID, "other": 1}) == [None]

    def test_any_matching_policy_is_enough(self):
        evolver = _evolver("unexpected", policies=[{"field": "a"}, {"field": "b"}])
        assert _observe(evolver, {**_VALID, "b": 1})[0] is not None

    def test_the_policy_gets_the_expected_and_the_observed_type(self):
        policies = [{"expected": ["int"], "observed": ["float"]}]
        assert _observe(_evolver("type_mismatch", policies=policies), {**_VALID, "debug": "x"}) == [
            None
        ]
        assert _observe(_evolver("type_mismatch", policies=policies), {**_VALID, "debug": 1.5})[0]

    def test_a_refused_field_does_not_block_another(self):
        evolver = _evolver("unexpected", policies=[{"field": "good"}])
        evolved = _observe(evolver, {**_VALID, "bad": 1, "good": 1})[0]
        assert list(evolved.fields) == ["temp", "debug", "good"]


class TestProtectedColumns:
    @pytest.mark.parametrize(
        "user", [_Check(column="debug"), _Check(other_column="debug"), _Check(columns=["debug"])]
    )
    def test_a_used_column_is_never_dropped(self, user):
        assert _observe(_evolver("missing", column_users=[user]), _NO_DEBUG) == [None]

    def test_a_used_column_can_widen_to_float_but_not_become_json(self):
        users = [_Check(column="debug")]
        assert _observe(
            _evolver("type_mismatch", column_users=users), {**_VALID, "debug": "x"}
        ) == [None]
        evolved = _observe(_evolver("type_mismatch", column_users=users), {**_VALID, "debug": 1.5})
        assert evolved[0].fields["debug"].type == "float"

    def test_an_unused_column_is_not_protected(self):
        evolver = _evolver("missing", column_users=[_Check(column="temp")])
        assert _observe(evolver, _NO_DEBUG)[0] is not None

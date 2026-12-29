"""Schema inference: `infer_contract` merges samples; `sample_records` reads them from a source."""

import json

import pytest

from streamdaq.io.sources import JsonlinesSource
from streamdaq.schema.base import SchemaField
from streamdaq.schema.inference import _decode, infer_contract, sample_records


class TestInferContract:
    def test_a_field_in_every_sample_is_required_and_others_are_optional(self):
        contract = infer_contract([{"a": 1, "b": "x"}, {"a": 2}])
        assert contract.fields == {
            "a": SchemaField(type="int", required=True, nullable=False),
            "b": SchemaField(type="str", required=False, nullable=False),
        }
        assert contract.version == 1

    @pytest.mark.parametrize(
        "values, expected",
        [
            ([1, 2.5], "float"),  # int and float merge into float
            ([True, 1], "json"),  # a bool never merges with an int
            (["x", 1], "json"),  # incompatible types merge into json
            ([{"k": 1}], "json"),  # a nested value is json
            ([[1, 2]], "json"),
        ],
    )
    def test_types_merge(self, values, expected):
        assert infer_contract([{"a": value} for value in values]).fields["a"].type == expected

    def test_a_null_makes_the_field_nullable_and_keeps_its_type(self):
        field = infer_contract([{"a": 1}, {"a": None}]).fields["a"]
        assert field == SchemaField(type="int", required=True, nullable=True)

    def test_a_field_that_is_only_ever_null_is_nullable_json(self):
        assert infer_contract([{"a": None}]).fields["a"] == SchemaField(
            type="json", required=True, nullable=True
        )


class TestDecode:
    def test_native_keeps_an_object_and_skips_anything_else(self, tmp_path):
        source = JsonlinesSource({"path": "x"})
        assert _decode(source, '{"a": 1}') == [{"a": 1}]
        assert _decode(source, "{bad") == []
        assert _decode(source, "[1]") == []

    def test_compact_keeps_the_decoder_records_and_skips_what_it_cannot_read(self):
        source = JsonlinesSource({"path": "x", "data_type": "compact", "decoder": "evb"})
        message = {"measurements": [{"fields": ["a"], "values": [[1], [2]]}]}
        assert _decode(source, json.dumps(message)) == [{"a": 1}, {"a": 2}]
        assert _decode(source, '{"no_measurements": []}') == []


class TestSampleRecords:
    def _source(self, tmp_path, lines: list[str]) -> JsonlinesSource:
        path = tmp_path / "in.jsonl"
        path.write_text("".join(f"{line}\n" for line in lines))
        return JsonlinesSource({"path": str(path), "mode": "static"})

    def test_only_valid_records_are_sampled(self, tmp_path):
        source = self._source(tmp_path, ['{"a": 1}', "{bad", "[1]", '{"a": 2}'])
        records = sample_records(source, sample_size=10, timeout_seconds=20)
        # A finite input ends the sampling before the timeout
        assert sorted(records, key=str) == [{"a": 1}, {"a": 2}]

    def test_stops_at_the_sample_size(self, tmp_path):
        source = self._source(tmp_path, [json.dumps({"a": n}) for n in range(5)])
        assert len(sample_records(source, sample_size=2, timeout_seconds=20)) == 2

    def test_no_valid_record_fails(self, tmp_path):
        source = self._source(tmp_path, ["{bad"])
        with pytest.raises(TimeoutError, match="schema can't be inferred"):
            sample_records(source, sample_size=10, timeout_seconds=5)

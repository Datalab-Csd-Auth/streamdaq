"""`SchemaContract` parses a declared schema and turns it into Pathway column types."""

import pathway as pw
import pytest

from streamdaq.schema.base import SchemaContract, SchemaField


def _field(dtype: str, required: bool = True, nullable: bool = False) -> dict:
    return {"type": dtype, "required": required, "nullable": nullable}


class TestFromParams:
    def test_every_field_becomes_a_schema_field(self):
        contract = SchemaContract.from_params({"x": _field("int"), "y": _field("str", False, True)})
        assert contract.fields == {
            "x": SchemaField(type="int", required=True, nullable=False),
            "y": SchemaField(type="str", required=False, nullable=True),
        }
        assert contract.version == 1

    @pytest.mark.parametrize(
        "spec",
        [
            "int",  # the old shorthand
            {"type": "int", "required": True},  # a missing key
            {**_field("int"), "default": 0},  # an unknown key
        ],
    )
    def test_a_field_without_exactly_the_three_keys_is_rejected(self, spec):
        with pytest.raises(ValueError, match="Schema field 'x': "):
            SchemaContract.from_params({"x": spec})

    def test_an_unknown_type_is_rejected_with_the_field_name(self):
        with pytest.raises(ValueError, match="Schema field 'x': type: Input should be 'int'"):
            SchemaContract.from_params({"x": _field("bytes")})

    def test_a_non_bool_flag_is_rejected(self):
        with pytest.raises(ValueError, match="Schema field 'x': required: .* valid boolean"):
            SchemaContract.from_params({"x": {"type": "int", "required": 1, "nullable": False}})


class TestSchemaField:
    def test_a_field_built_in_python_is_checked_too(self):
        with pytest.raises(ValueError, match="type"):
            SchemaField(type="decimal", required=True, nullable=False)


class TestToPwSchema:
    def test_only_a_required_non_nullable_field_drops_none(self):
        contract = SchemaContract.from_params(
            {
                "a": _field("int"),
                "b": _field("float", required=False),
                "c": _field("str", nullable=True),
                "d": _field("json"),
            }
        )
        assert contract._to_pw_schema().typehints() == {
            "a": int,
            "b": float | None,
            "c": str | None,
            "d": pw.Json,
        }

    def test_an_optional_field_defaults_to_none(self):
        contract = SchemaContract.from_params({"a": _field("int"), "b": _field("int", False)})
        assert contract._to_pw_schema().default_values() == {"b": None}


class TestFromJson:
    def _typed(self, records: list[dict], fields: dict) -> pw.Table:
        contract = SchemaContract.from_params(fields)
        table = pw.debug.table_from_rows(
            pw.schema_from_types(record=pw.Json), [(pw.Json(record),) for record in records]
        )
        return table.select(**contract._from_json(pw.this.record))

    def test_columns_are_read_by_name_and_typed_like_to_pw_schema(self):
        table = self._typed(
            [{"a": 1, "b": 2, "c": "x", "d": {"k": 1}, "e": True}],
            {
                "a": _field("int"),
                "b": _field("float"),
                "c": _field("str", nullable=True),
                "d": _field("json"),
                "e": _field("bool"),
            },
        )
        assert table.schema.typehints() == {
            "a": int,
            "b": float,
            "c": str | None,
            "d": pw.Json,
            "e": bool,
        }
        row = pw.debug.table_to_pandas(table).iloc[0]
        # An int is a valid float, so it's read as one
        assert (row["a"], row["b"], row["c"], row["d"].value, row["e"]) == (
            1,
            2.0,
            "x",
            {"k": 1},
            True,
        )

    def test_an_absent_optional_field_reads_as_none(self):
        table = self._typed([{"a": 1}], {"a": _field("int"), "b": _field("str", False, True)})
        assert pw.debug.table_to_pandas(table).iloc[0]["b"] is None


class TestEvolve:
    def test_changes_set_or_drop_fields_in_the_next_version(self):
        contract = SchemaContract.from_params({"a": _field("int"), "b": _field("int")})
        new = SchemaField(type="str", required=False, nullable=True)
        evolved = contract.evolve({"a": None, "b": new, "c": new})
        assert evolved == SchemaContract(fields={"b": new, "c": new}, version=2)
        # The original is untouched
        assert (list(contract.fields), contract.version) == (["a", "b"], 1)

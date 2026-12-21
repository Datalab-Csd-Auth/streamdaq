"""The custom-source runtime resolves native and compact factories into a native ``pw.Table``."""

import json

import pandas as pd
import pathway as pw
import pytest

from streamdaq.custom import source
from streamdaq.io.sources.registry import SOURCE_REGISTRY

_EVB = {
    "name": "Temp",
    "tags": {"plant": "F"},
    "fields": ["time", "temperature"],
    "values": [[1645334535000, 60.0]],
}
_DATA_SCHEMA = pw.schema_from_types(data=str)
_COMPACT_PARAMS = {
    "data_type": "compact",
    "decoder": "evb",
    "schema": {
        "temperature": {"type": "float", "required": True, "nullable": False},
        "plant": {"type": "str", "required": True, "nullable": False},
    },
}


def _build_input(name: str, params: dict):
    return SOURCE_REGISTRY[name](params)


class TestNativeSource:
    def test_returns_the_factory_table(self):
        @source(name="NativeTable")
        def _native(**params):
            return pw.debug.table_from_pandas(pd.DataFrame({"x": [1, 2, 3]}))

        table = _build_input("NativeTable", {"connector_params": {}})()
        assert sorted(pw.debug.table_to_pandas(table)["x"].tolist()) == [1, 2, 3]

    def test_connector_params_are_forwarded_as_kwargs(self):
        @source(name="NativeEcho")
        def _native(**connector_params):
            value = connector_params["value"]
            return pw.debug.table_from_pandas(pd.DataFrame({"x": [value]}))

        table = _build_input("NativeEcho", {"connector_params": {"value": 42}})()
        assert pw.debug.table_to_pandas(table)["x"].tolist() == [42]

    def test_flat_params_minus_data_type_become_connector_params(self):
        @source(name="NativeFlat")
        def _native(**connector_params):
            return pw.debug.table_from_pandas(pd.DataFrame(connector_params))

        table = _build_input("NativeFlat", {"a": [1], "data_type": "native"})()
        result = pw.debug.table_to_pandas(table)
        assert result["a"].tolist() == [1]
        assert "data_type" not in result.columns

    def test_non_table_return_raises_a_clear_error(self):
        @source(name="NativeBad")
        def _native(**params):
            return "not a table"

        with pytest.raises(TypeError, match="custom source must return a `pw.Table`"):
            _build_input("NativeBad", {"connector_params": {}})()


class TestCompactSource:
    def test_decodes_the_data_column(self):
        @source(name="CompactEVB", parse=True)
        def _compact(**params):
            return pw.debug.table_from_rows(_DATA_SCHEMA, [(json.dumps({"measurements": [_EVB]}),)])

        table = _build_input("CompactEVB", _COMPACT_PARAMS)()
        row = pw.debug.table_to_pandas(table).iloc[0]
        assert (row["temperature"], row["plant"]) == (60.0, "F")

    def test_non_table_return_raises_a_clear_error(self):
        @source(name="CompactBad", parse=True)
        def _compact(**params):
            return "not a table"

        with pytest.raises(TypeError, match="custom source must return a `pw.Table`"):
            _build_input("CompactBad", _COMPACT_PARAMS)()


class TestParsedSource:
    """`@source(parse=True)`: the factory returns messages, and streamdaq parses them."""

    def _register(self, name: str, lines: list[str]) -> None:
        @source(name=name, parse=True)
        def _messages(**params):
            return pw.debug.table_from_rows(_DATA_SCHEMA, [(line,) for line in lines])

    def test_read_untyped_is_the_factory_table(self):
        self._register("Lines", ['{"temperature": 1.5}'])
        table = _build_input("Lines", {}).read_untyped()
        assert pw.debug.table_to_pandas(table)["data"].tolist() == ['{"temperature": 1.5}']

    def test_native_messages_are_parsed_with_the_contract(self):
        self._register("Parsed", ['{"temperature": 1.5}', "{bad"])
        schema = {"temperature": _COMPACT_PARAMS["schema"]["temperature"]}
        table = _build_input("Parsed", {"schema": schema})()
        # The message that isn't JSON is dropped, and the stream goes on
        assert pw.debug.table_to_pandas(table).to_dict("records") == [{"temperature": 1.5}]

    def test_without_a_schema_it_is_inferred_by_default(self):
        self._register("Inferred", [])
        assert _build_input("Inferred", {}).infer_schema is not None

    def test_parsing_needs_a_contract(self):
        # Outside a task, nothing infers the schema before the read
        self._register("NoContract", [])
        with pytest.raises(ValueError, match="needs a 'schema'"):
            _build_input("NoContract", {})()


class TestSourceName:
    def test_errors_name_the_custom_source(self):
        @source(name="Rows")
        def _rows(**params):
            return pw.debug.table_from_markdown("x\n1")

        with pytest.raises(ValueError, match="The 'Rows' source can't read raw messages"):
            _build_input("Rows", {"data_type": "compact", "decoder": "evb"})

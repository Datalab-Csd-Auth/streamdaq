"""The custom-source runtime parses the raw messages of native and compact factories into a
native ``pw.Table``."""

import json

import pathway as pw
import pytest

from streamdaq.custom import source
from streamdaq.io.sources.registry import SOURCE_REGISTRY
from streamdaq.schema.contract import SchemaContract

_EVB = {
    "name": "Temp",
    "tags": {"plant": "F"},
    "fields": ["time", "temperature"],
    "values": [[1645334535000, 60.0]],
}


def _build_input(name: str, params: dict):
    return SOURCE_REGISTRY[name](params)


def _raw(*messages: dict) -> pw.Table:
    """Raw messages, as a connector reads them with ``format="raw"``."""
    rows = [(json.dumps(message),) for message in messages]
    return pw.debug.table_from_rows(schema=pw.schema_from_types(data=str), rows=rows)


class TestNativeSource:
    def test_parses_the_factory_messages(self):
        @source(name="NativeTable")
        def _native(**params):
            return _raw({"x": 1}, {"x": 2}, {"x": 3})

        table = _build_input("NativeTable", {"schema": {"x": "int"}})()
        assert sorted(pw.debug.table_to_pandas(table)["x"].tolist()) == [1, 2, 3]

    def test_connector_params_are_forwarded_as_kwargs(self):
        @source(name="NativeEcho")
        def _native(**connector_params):
            return _raw({"x": connector_params["value"]})

        table = _build_input(
            "NativeEcho", {"connector_params": {"value": 42}, "schema": {"x": "int"}}
        )()
        assert pw.debug.table_to_pandas(table)["x"].tolist() == [42]

    def test_flat_params_minus_reserved_ones_become_connector_params(self):
        factory_params = {}

        @source(name="NativeFlat")
        def _native(**connector_params):
            factory_params.update(connector_params)
            return _raw({"x": 1})

        _build_input("NativeFlat", {"a": 1, "data_format": "native", "schema": {"x": "int"}})()
        assert factory_params == {"a": 1}

    def test_non_table_return_raises_a_clear_error(self):
        @source(name="NativeBad")
        def _native(**params):
            return "not a table"

        with pytest.raises(TypeError, match="native custom source must return a `pw.Table`"):
            _build_input("NativeBad", {"connector_params": {}})()

    def test_a_typed_table_raises_a_clear_error(self):
        @source(name="NativeTyped")
        def _native(**params):
            return pw.debug.table_from_markdown("x\n1")

        with pytest.raises(TypeError, match="raw messages in a `data` column"):
            _build_input("NativeTyped", {"connector_params": {}})()


class TestCompactSource:
    def test_parses_then_applies_post_transform(self):
        @source(name="CompactEVB", data_format="compact")
        def _compact(**params):
            def post_transform(native_table):
                return native_table.select(*native_table, doubled=native_table.temperature * 2)

            return _raw({"measurements": [_EVB]}), post_transform

        schema = {"temperature": "float", "plant": "str"}
        table = _build_input("CompactEVB", {"schema": schema})()
        row = pw.debug.table_to_pandas(table).iloc[0]
        assert row["temperature"] == 60.0
        assert row["doubled"] == 120.0
        assert row["plant"] == "F"

    def test_schema_discovery_uses_the_timeout(self, monkeypatch):
        import streamdaq.io.sources.base as sources_base

        discover_kwargs = {}

        def discover(**kwargs):
            discover_kwargs.update(kwargs)
            return SchemaContract()

        monkeypatch.setattr(sources_base, "discover_schema", discover)
        factory_params = {}

        @source(name="CompactTimeout", data_format="compact")
        def _compact(**params):
            factory_params.update(params)
            return _raw(), lambda native_table: native_table

        _build_input("CompactTimeout", {"timeout": 60, "data_format": "compact", "a": 1})()
        assert discover_kwargs["timeout_seconds"] == 60
        assert factory_params == {"a": 1}

    def test_decorator_format_wins_over_the_params(self):
        @source(name="CompactDespiteParams", data_format="compact")
        def _compact(**params):
            return _raw({"measurements": [_EVB]}), lambda native_table: native_table

        params = {"data_type": "native", "schema": {"temperature": "float"}}
        table = _build_input("CompactDespiteParams", params)()
        assert pw.debug.table_to_pandas(table).iloc[0]["temperature"] == 60.0

    def test_declared_schema_skips_discovery(self, monkeypatch):
        import streamdaq.io.sources.base as sources_base

        def discover(**kwargs):
            raise AssertionError("a declared schema must not be sniffed")

        monkeypatch.setattr(sources_base, "discover_schema", discover)

        @source(name="CompactDeclared", data_format="compact")
        def _compact(**params):
            return _raw({"measurements": [_EVB]}), lambda native_table: native_table

        # Only the declared columns come out; sniffing would also add the "plant" tag
        table = _build_input("CompactDeclared", {"schema": {"temperature": "float"}})()
        row = pw.debug.table_to_pandas(table).iloc[0]
        assert row["temperature"] == 60.0
        assert "plant" not in table.column_names()

    def test_non_tuple_return_raises_a_clear_error(self):
        @source(name="CompactBad", data_format="compact")
        def _compact(**params):
            return pw.debug.table_from_markdown("x\n1")

        with pytest.raises(TypeError, match="compact custom source must return"):
            _build_input("CompactBad", {"connector_params": {}})()

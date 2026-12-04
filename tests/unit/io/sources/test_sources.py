"""Tests for the built-in source classes and their auto-registration."""

import json
from unittest.mock import patch

import pandas as pd
import pathway as pw
import pytest

from streamdaq.io.sources import SOURCE_REGISTRY
from streamdaq.io.sources.base import BaseSource
from streamdaq.io.sources.jsonlines_source import JsonlinesSource
from streamdaq.io.sources.kafka_source import KafkaSource
from streamdaq.io.sources.mqtt_source import MqttSource
from streamdaq.io.sources.parquet_source import ParquetSource
from streamdaq.io.sources.python_source import PythonConnectorSource
from streamdaq.schema.contract import SchemaContract


class TestSourceRegistration:
    def test_all_built_in_sources_are_registered_by_type(self):
        assert {"parquet", "python_connector", "kafka", "mqtt", "jsonlines"} == set(SOURCE_REGISTRY)

    def test_registry_value_builds_the_matching_source_instance(self):
        source = SOURCE_REGISTRY["mqtt"]({"connector_params": {"uri": "mqtt://b/t"}})
        assert isinstance(source, MqttSource)


class TestParamSplitting:
    def test_reserved_keys_are_excluded_from_connector_params(self):
        source = MqttSource({"data_type": "native", "schema": {"x": "int"}, "uri": "mqtt://b/t"})
        assert source.data_type == "native"
        assert source.schema_params == {"x": "int"}
        assert source.connector_params == {"uri": "mqtt://b/t"}

    def test_python_connector_captures_module_and_class(self):
        source = PythonConnectorSource(
            {"module": "pkg.mod", "class_name": "Subject", "data_type": "native", "arg": 1}
        )
        assert (source.module, source.class_name) == ("pkg.mod", "Subject")
        assert source.connector_params == {"arg": 1}

    def test_timeout_is_reserved(self):
        assert MqttSource({"uri": "mqtt://b/t"}).timeout is None
        source = MqttSource({"timeout": 60, "uri": "mqtt://b/t"})
        assert source.timeout == 60
        assert source.connector_params == {"uri": "mqtt://b/t"}

    def test_python_connector_reserves_timeout(self):
        source = PythonConnectorSource(
            {"module": "pkg.mod", "class_name": "Subject", "timeout": 60, "arg": 1}
        )
        assert source.timeout == 60
        assert source.connector_params == {"arg": 1}


class TestBaseSource:
    def test_a_source_without_read_raw_cannot_be_created(self):
        class _NoReadRaw(BaseSource):
            pass

        with pytest.raises(TypeError, match="read_raw"):
            _NoReadRaw({})

    def test_an_unknown_data_type_fails_at_construction(self):
        with pytest.raises(ValueError, match="wide"):
            MqttSource({"data_type": "wide", "uri": "mqtt://b/t"})


class TestMqttSource:
    def test_reads_raw_messages_with_a_unique_client_id(self):
        source = MqttSource({"uri": "mqtt://broker/topic", "schema": {"x": "int"}})
        with patch("streamdaq.io.sources.mqtt_source.pw.io.mqtt.read") as mock_read:
            source.read_raw()
            call = mock_read.call_args.kwargs
            assert "client_id=streamdaq_reader_" in call["uri"]
            assert call["format"] == "raw"
            assert "schema" not in call

    def test_schema_discovery_uses_the_timeout(self):
        source = MqttSource({"uri": "mqtt://b/t", "data_type": "compact", "timeout": 60})
        with patch("streamdaq.io.sources.base.discover_schema") as mock_discover:
            mock_discover.return_value = SchemaContract()
            source.contract()
            assert mock_discover.call_args.kwargs["timeout_seconds"] == 60

    def test_schema_discovery_keeps_the_sniffer_default(self):
        source = MqttSource({"uri": "mqtt://b/t", "data_type": "compact"})
        with patch("streamdaq.io.sources.base.discover_schema") as mock_discover:
            mock_discover.return_value = SchemaContract()
            source.contract()
            assert mock_discover.call_args.kwargs["timeout_seconds"] == 20


class TestKafkaSource:
    def test_reads_raw_messages_and_defaults_group_id(self):
        source = KafkaSource({"topic": "t"})
        with patch("streamdaq.io.sources.kafka_source.pw.io.kafka.read") as mock_read:
            source.read_raw()
            call = mock_read.call_args.kwargs
            assert call["format"] == "raw"
            assert call["rdkafka_settings"]["group.id"].startswith("streamdaq_reader_")


class TestParquetSource:
    def test_reads_parquet_into_a_pathway_table(self, tmp_path):
        path = tmp_path / "data.parquet"
        pd.DataFrame({"x": [1, 2, 3]}).to_parquet(path)

        table = ParquetSource({"path": str(path)})()
        assert sorted(pw.debug.table_to_pandas(table)["x"].tolist()) == [1, 2, 3]

    def test_result_survives_dill_serialization(self, tmp_path):
        import dill

        path = tmp_path / "data.parquet"
        pd.DataFrame({"x": [1, 2, 3]}).to_parquet(path)

        source = dill.loads(dill.dumps(ParquetSource({"path": str(path)})))
        assert sorted(pw.debug.table_to_pandas(source())["x"].tolist()) == [1, 2, 3]

    def test_compact_data_format_is_rejected(self):
        with pytest.raises(ValueError, match="does not support the 'compact' data format"):
            ParquetSource({"path": "/tmp/data.parquet", "data_type": "compact"})


class _RawSource(BaseSource):
    """Reads the ``messages`` param as raw JSON text, one message per row, like the built-in
    sources do."""

    def read_raw(self) -> pw.Table:
        rows = [
            (message if isinstance(message, str) else json.dumps(message),)
            for message in self.connector_params["messages"]
        ]
        return pw.debug.table_from_rows(schema=pw.schema_from_types(data=str), rows=rows)


def _rows(params: dict) -> list[dict]:
    # The raw path: compact data, custom sources and schema monitoring parse messages this way
    table = _RawSource(params).read_parsed()
    return pw.debug.table_to_pandas(table).to_dict("records")


def _evb(measurement: dict) -> dict:
    return {"measurements": [measurement]}


_TEMP = {
    "name": "T",
    "tags": {"plant": "F"},
    "fields": ["time", "temp"],
    "values": [[1645334535000, 60.5]],
}


class _EVBListSource(_RawSource):
    def __init__(self, params: dict) -> None:
        super().__init__({**params, "messages": [_evb(_TEMP)]})


class TestNativeMessages:
    def test_declared_schema_gives_typed_columns_and_ignores_extra_fields(self):
        rows = _rows(
            {
                "schema": {"reading": "int", "temp": "float", "unit": "str"},
                "messages": [{"reading": 1, "temp": 20, "unit": "u1", "extra": True}],
            }
        )
        assert rows == [{"reading": 1, "temp": 20.0, "unit": "u1"}]

    def test_nonconforming_messages_are_dropped(self):
        rows = _rows(
            {
                "schema": {"reading": "int", "temp": "float"},
                "messages": [
                    {"reading": 1, "temp": 20.5},
                    {"reading": 2},  # missing
                    {"reading": 3, "temp": None},  # null
                    {"reading": 4, "temp": "hot"},  # wrong type
                    "this is not json",
                ],
            }
        )
        assert rows == [{"reading": 1, "temp": 20.5}]

    def test_without_a_schema_it_is_sniffed(self):
        with patch("streamdaq.io.sources.base.discover_schema") as mock_discover:
            mock_discover.return_value = SchemaContract.from_schema_params({"reading": "int"})
            rows = _rows({"messages": [{"reading": 1, "temp": 20.5}]})
        assert rows == [{"reading": 1}]


class TestTypedNativeRead:
    """Native data without schema monitoring is parsed by the connector, with a Pathway schema."""

    @staticmethod
    def _read(tmp_path, schema: dict, messages: list) -> list[dict]:
        path = tmp_path / "data.jsonl"
        path.write_text(
            "".join((m if isinstance(m, str) else json.dumps(m)) + "\n" for m in messages)
        )
        source = JsonlinesSource({"path": str(path), "mode": "static", "schema": schema})
        return pw.debug.table_to_pandas(source(), include_id=False).to_dict("records")

    def test_declared_schema_gives_typed_columns(self, tmp_path):
        rows = self._read(
            tmp_path,
            {"reading": "int", "temp": "float", "unit": "str"},
            [{"reading": 1, "temp": 20.5, "unit": "u1"}],
        )
        assert rows == [{"reading": 1, "temp": 20.5, "unit": "u1"}]

    def test_nonconforming_messages_are_dropped(self, tmp_path):
        rows = self._read(
            tmp_path,
            {"reading": "int", "temp": "float"},
            [
                {"reading": 1, "temp": 20.5},
                {"reading": 2},  # missing
                {"reading": 3, "temp": None},  # null
                {"reading": 4, "temp": "hot"},  # wrong type
                "this is not json",
            ],
        )
        assert rows == [{"reading": 1, "temp": 20.5}]

    def test_optional_and_nullable_fields_may_be_none(self, tmp_path):
        schema = {
            "reading": "int",
            "temp": {"type": "float", "required": False},
            "unit": {"type": "str", "nullable": True},
        }
        rows = self._read(tmp_path, schema, [{"reading": 1, "unit": None}])
        assert rows == [{"reading": 1, "temp": None, "unit": None}]

    def test_without_a_schema_it_fails(self):
        with pytest.raises(ValueError, match="needs a 'schema' when schema monitoring is off"):
            MqttSource({"uri": "mqtt://b/t"})()

    def test_mqtt_reads_json_with_the_schema(self):
        source = MqttSource({"uri": "mqtt://b/t", "schema": {"x": "int"}})
        with patch("streamdaq.io.sources.mqtt_source.pw.io.mqtt.read") as mock_read:
            source()
            call = mock_read.call_args.kwargs
            assert call["format"] == "json"
            assert call["schema"].column_names() == ["x"]
            assert "client_id=streamdaq_reader_" in call["uri"]

    def test_kafka_reads_json_with_the_schema(self):
        source = KafkaSource({"topic": "t", "schema": {"x": "int"}})
        with patch("streamdaq.io.sources.kafka_source.pw.io.kafka.read") as mock_read:
            source()
            call = mock_read.call_args.kwargs
            assert call["format"] == "json"
            assert call["schema"].column_names() == ["x"]
            assert call["rdkafka_settings"]["group.id"].startswith("streamdaq_reader_")


class TestCompactMessages:
    def test_rows_get_time_fields_and_tags_by_name(self):
        rows = _rows(
            {
                "data_type": "compact",
                "schema": {"temp": "float", "count": "int", "plant": "str"},
                "messages": [
                    _evb(
                        {
                            "name": "T",
                            "tags": {"plant": "F"},
                            "fields": ["time", "count", "temp"],
                            "values": [[1645334535000, 3, 60.5], [1645334536000, 4, 61.0]],
                        }
                    )
                ],
            }
        )
        assert rows == [
            {"temp": 60.5, "count": 3, "plant": "F", "time": 1645334535000},
            {"temp": 61.0, "count": 4, "plant": "F", "time": 1645334536000},
        ]

    def test_str_fields_keep_their_type(self):
        rows = _rows(
            {
                "data_type": "compact",
                "schema": {"state": "str"},
                "messages": [
                    _evb(
                        {
                            "name": "T",
                            "tags": {},
                            "fields": ["time", "state"],
                            "values": [[1645334535000, "on"]],
                        }
                    )
                ],
            }
        )
        assert rows == [{"state": "on", "time": 1645334535000}]

    @pytest.mark.parametrize(
        "keys",
        [("Name", "Tags", "FIELDS", "Values"), (" name", "tags ", " fields ", "values")],
        ids=["case", "spaces"],
    )
    def test_keys_are_matched_regardless_of_case_and_spaces(self, keys):
        name, tags, fields, values = keys
        measurement = {name: "T", tags: {"plant": "F"}, fields: ["time", "temp"]}
        measurement[values] = [[1645334535000, 60.5]]
        rows = _rows(
            {
                "data_type": "compact",
                "schema": {"temp": "float", "plant": "str"},
                "messages": [_evb(measurement)],
            }
        )
        assert rows == [{"temp": 60.5, "plant": "F", "time": 1645334535000}]

    def test_a_measurement_without_tags_is_dropped(self):
        without_tags = {key: value for key, value in _TEMP.items() if key != "tags"}
        rows = _rows(
            {
                "data_type": "compact",
                "schema": {"temp": "float"},
                "messages": [_evb(without_tags), _evb(_TEMP)],
            }
        )
        assert rows == [{"temp": 60.5, "time": 1645334535000}]

    def test_extra_fields_and_tags_are_ignored(self):
        rows = _rows(
            {"data_type": "compact", "schema": {"temp": "float"}, "messages": [_evb(_TEMP)]}
        )
        assert rows == [{"temp": 60.5, "time": 1645334535000}]


class TestDeclaredCompactSchema:
    @pytest.mark.parametrize(
        "schema",
        [
            {"temp": "float", "plant": "str"},
            {"fields": {"temp": "float"}, "tags": {"plant": "str"}},
        ],
        ids=["flat", "nested"],
    )
    def test_flat_and_nested_forms_give_the_same_columns(self, schema):
        table = _EVBListSource({"data_type": "compact", "schema": schema})()
        row = pw.debug.table_to_pandas(table).iloc[0]
        assert (row["time"], row["temp"], row["plant"]) == (1645334535000, 60.5, "F")

    def test_nested_tags_must_be_str(self):
        with pytest.raises(ValueError, match="declare them as 'str'"):
            _EVBListSource(
                {"data_type": "compact", "schema": {"fields": {}, "tags": {"plant": "int"}}}
            )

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
from streamdaq.schema.base import SchemaContract, SchemaField


def _field(dtype: str) -> dict:
    return {"type": dtype, "required": True, "nullable": False}


class TestSourceRegistration:
    def test_all_built_in_sources_are_registered_by_type(self):
        assert {"parquet", "python_connector", "kafka", "mqtt", "jsonlines"} == set(SOURCE_REGISTRY)

    def test_registry_value_builds_the_matching_source_instance(self):
        source = SOURCE_REGISTRY["mqtt"]({"connector_params": {"uri": "mqtt://b/t"}})
        assert isinstance(source, MqttSource)


class TestParamSplitting:
    def test_reserved_keys_are_excluded_from_connector_params(self):
        source = MqttSource(
            {"data_type": "native", "schema": {"x": _field("int")}, "uri": "mqtt://b/t"}
        )
        assert source.data_type == "native"
        assert source.contract.fields == {
            "x": SchemaField(type="int", required=True, nullable=False)
        }
        assert source.connector_params == {"uri": "mqtt://b/t"}

    def test_python_connector_captures_module_and_class(self):
        source = PythonConnectorSource(
            {"module": "pkg.mod", "class_name": "Subject", "data_type": "native", "arg": 1}
        )
        assert (source.module, source.class_name) == ("pkg.mod", "Subject")
        assert source.connector_params == {"arg": 1}


class TestInferSchemaParam:
    def test_without_a_schema_it_is_inferred_with_the_defaults(self):
        source = MqttSource({"uri": "mqtt://b/t"})
        assert source.infer_schema == {"sample_size": 50, "timeout_seconds": 20}
        assert "infer_schema" not in source.connector_params

    def test_a_declared_schema_is_not_inferred(self):
        assert (
            MqttSource({"uri": "mqtt://b/t", "schema": {"x": _field("int")}}).infer_schema is None
        )

    def test_a_source_that_cannot_read_raw_messages_keeps_today_s_behaviour(self):
        assert ParquetSource({"path": "x"}).infer_schema is None

    def test_a_missing_setting_takes_its_default(self):
        source = MqttSource({"uri": "mqtt://b/t", "infer_schema": {"sample_size": 5}})
        assert source.infer_schema == {"sample_size": 5, "timeout_seconds": 20}

    @pytest.mark.parametrize(
        "source_class, params, error",
        [
            (MqttSource, {"infer_schema": True}, "takes the inference settings"),
            (MqttSource, {"infer_schema": False}, "takes the inference settings"),
            (MqttSource, {"schema": {"x": _field("int")}, "infer_schema": {}}, "not both"),
            (MqttSource, {"infer_schema": {"first_n": 5}}, "Unknown 'infer_schema' settings"),
            (ParquetSource, {"path": "x", "infer_schema": {}}, "can't be inferred"),
        ],
    )
    def test_invalid_settings_fail_at_construction(self, source_class, params, error):
        with pytest.raises(ValueError, match=error):
            source_class({"uri": "mqtt://b/t", **params})

    def test_compact_without_a_schema_is_inferred_through_its_decoder(self):
        source = MqttSource({"uri": "mqtt://b/t", "data_type": "compact", "decoder": "evb"})
        assert source.infer_schema is not None


class TestBaseSource:
    def test_a_source_without_read_typed_cannot_be_created(self):
        class _NoReadTyped(BaseSource):
            pass

        with pytest.raises(TypeError, match="read_typed"):
            _NoReadTyped({})

    def test_an_unknown_data_type_fails_at_construction(self):
        with pytest.raises(ValueError, match="wide"):
            MqttSource({"data_type": "wide", "uri": "mqtt://b/t"})

    def test_a_schema_contract_is_used_as_it_is(self):
        contract = SchemaContract(
            fields={"x": SchemaField(type="int", required=True, nullable=False)}
        )
        assert MqttSource({"uri": "mqtt://b/t", "schema": contract}).contract is contract

    def test_an_invalid_schema_fails_at_construction(self):
        with pytest.raises(ValueError, match="Schema field 'x'"):
            MqttSource({"uri": "mqtt://b/t", "schema": {"x": "int"}})

    @pytest.mark.parametrize(
        "params, error",
        [
            ({"schema": {"x": _field("int")}}, "needs a 'decoder'"),
            ({"schema": {"x": _field("int")}, "decoder": "unknown"}, "needs a 'decoder'"),
        ],
    )
    def test_compact_needs_a_decoder(self, params, error):
        with pytest.raises(ValueError, match=error):
            MqttSource({"uri": "mqtt://b/t", "data_type": "compact", **params})

    def test_reading_raw_messages_is_unsupported_by_default(self):
        with pytest.raises(ValueError, match="can't read raw messages"):
            ParquetSource({"path": "x"}).read_untyped()


class TestMqttSource:
    def test_native_call_injects_unique_client_id_and_json_format(self):
        source = MqttSource({"uri": "mqtt://broker/topic", "schema": {"x": _field("int")}})
        with patch("streamdaq.io.sources.mqtt_source.pw.io.mqtt.read") as mock_read:
            source()
            call = mock_read.call_args.kwargs
            assert "client_id=streamdaq_reader_" in call["uri"]
            assert call["format"] == "json"

    @pytest.mark.parametrize("method, fmt", [("read_typed", "json"), ("read_untyped", "raw")])
    def test_the_read_sets_the_format(self, method, fmt):
        # The user's format is overridden: the contract only describes JSON
        source = MqttSource({"uri": "mqtt://b/t", "format": "plaintext"})
        with patch("streamdaq.io.sources.mqtt_source.pw.io.mqtt.read") as mock_read:
            getattr(source, method)()
            assert mock_read.call_args.kwargs["format"] == fmt


class TestKafkaSource:
    @pytest.mark.parametrize("method, fmt", [("read_typed", "json"), ("read_untyped", "raw")])
    def test_the_read_sets_the_format(self, method, fmt):
        source = KafkaSource({"topic": "t", "format": "plaintext"})
        with patch("streamdaq.io.sources.kafka_source.pw.io.kafka.read") as mock_read:
            getattr(source, method)()
            assert mock_read.call_args.kwargs["format"] == fmt

    def test_native_call_defaults_group_id(self):
        source = KafkaSource({"topic": "t"})
        with patch("streamdaq.io.sources.kafka_source.pw.io.kafka.read") as mock_read:
            source()
            rdkafka_settings = mock_read.call_args.kwargs["rdkafka_settings"]
            assert rdkafka_settings["group.id"].startswith("streamdaq_reader_")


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

    def test_a_schema_reads_and_types_only_its_columns(self, tmp_path):
        path = tmp_path / "data.parquet"
        pd.DataFrame({"x": [1, 2], "y": ["a", "b"]}).to_parquet(path)

        table = ParquetSource({"path": str(path), "schema": {"x": _field("float")}})()
        assert table.schema.typehints() == {"x": float}
        assert sorted(pw.debug.table_to_pandas(table)["x"].tolist()) == [1.0, 2.0]

    def test_compact_data_format_is_rejected(self):
        with pytest.raises(ValueError, match="can't read compact data"):
            ParquetSource(
                {
                    "path": "/tmp/data.parquet",
                    "data_type": "compact",
                    "decoder": "evb",
                    "schema": {"x": _field("int")},
                }
            )


class TestJsonlinesSource:
    def test_read_untyped_gives_each_line_as_data(self, tmp_path):
        path = tmp_path / "in.jsonl"
        path.write_text('{"x": 1}\n{bad\n')

        table = JsonlinesSource({"path": str(path), "mode": "static"}).read_untyped()
        assert sorted(pw.debug.table_to_pandas(table)["data"].tolist()) == ['{"x": 1}', "{bad"]


class _EVBListSource(BaseSource):
    def read_typed(self, schema=None) -> pw.Table:
        raise AssertionError("a compact source reads raw messages")

    def read_untyped(self) -> pw.Table:
        message = {
            "name": "T",
            "tags": {"plant": "F"},
            "fields": ["time", "temp"],
            "values": [[1645334535000, 60.5]],
        }
        # A message the decoder can't read sits next to the valid one
        rows = [(json.dumps({"measurements": [message]}),), ("{bad",)]
        return pw.debug.table_from_rows(pw.schema_from_types(data=str), rows)


class TestDeclaredCompactSchema:
    def test_fields_and_tags_are_read_by_name(self):
        schema = {"time": _field("int"), "temp": _field("float"), "plant": _field("str")}
        table = _EVBListSource({"data_type": "compact", "decoder": "evb", "schema": schema})()
        rows = pw.debug.table_to_pandas(table).to_dict("records")
        # The unreadable message is dropped, and the stream goes on
        assert rows == [{"time": 1645334535000, "temp": 60.5, "plant": "F"}]

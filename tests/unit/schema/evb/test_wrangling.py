import pathway as pw

from streamdaq.schema.evb.definitions import EVBSchema, _StreamdaqInternalColumnNames
from streamdaq.schema.evb.wrangling import (
    _construct_validation_errors_report_if_needed,
    _validate_with_pydantic,
    convert_raw_evb_to_native_format,
)


class _FakeJson:
    """Mimics pw.Json's .as_dict() interface for testing."""

    def __init__(self, data: dict):
        self._data = data

    def as_dict(self):
        return self._data


class TestConstructValidationErrorsReport:
    def test_no_errors_returns_none(self):
        assert _construct_validation_errors_report_if_needed(pydantic_errors="") is None

    def test_pydantic_errors_included(self):
        result = _construct_validation_errors_report_if_needed(pydantic_errors="field required")
        assert result == {_StreamdaqInternalColumnNames.PYDANTIC_ERRORS: "field required"}


class TestValidateWithPydantic:
    def test_valid_message_returns_none(self):
        measurement = _FakeJson(
            {
                "name": "Temp",
                "tags": {"plant": "Factory", "unit_id": "001"},
                "type": "Points",
                "fields": ["time", "temp"],
                "values": [[1645334535000, 60]],
            }
        )
        result = _validate_with_pydantic((measurement,))
        assert result is None

    def test_invalid_message_returns_error_string(self):
        measurement = _FakeJson({"name": 123})
        result = _validate_with_pydantic((measurement,))
        assert result is not None
        assert isinstance(result, str)
        assert "validation error" in result.lower()


class TestConvertRawEVBToNativeFormat:
    def test_converts_valid_evb_to_native_columns(self):
        evb_data = {
            "name": "Temp",
            "tags": {"plant": "F"},
            "type": "Points",
            "fields": ["time", "temperature", "humidity"],
            "values": [[1645334535000, 60.0, 55.0]],
        }
        table = pw.debug.table_from_rows(schema=EVBSchema, rows=[([pw.Json(evb_data)],)])
        native_schema = {
            "fields": (("temperature", float), ("humidity", float)),
            "tags": (("plant", str),),
        }
        result = convert_raw_evb_to_native_format(table, native_schema)
        df = pw.debug.table_to_pandas(result)

        assert len(df) == 1
        row = df.iloc[0]
        assert row["temperature"] == 60.0
        assert row["humidity"] == 55.0
        assert row["time"] == 1645334535000
        assert row["name"] == "Temp"
        assert row["type"] == "Points"
        assert row["plant"] == "F"
        assert row["validation_errors_report"] is None


def _convert_one(measurement: dict, fields: tuple, tags: tuple = ()) -> dict:
    table = pw.debug.table_from_rows(schema=EVBSchema, rows=[([pw.Json(measurement)],)])
    result = convert_raw_evb_to_native_format(table, {"fields": fields, "tags": tags})
    return pw.debug.table_to_pandas(result).iloc[0].to_dict()


class TestEVBFieldMapping:
    def test_fields_are_matched_by_name_not_position(self):
        row = _convert_one(
            {
                "name": "T",
                "fields": ["time", "count", "temp"],
                "values": [[1645334535000, 3, 60.5]],
            },
            fields=(("temp", float), ("count", int)),
        )
        assert (row["temp"], row["count"]) == (60.5, 3)

    def test_int_and_str_fields_keep_their_type(self):
        row = _convert_one(
            {
                "name": "T",
                "tags": {},
                "fields": ["time", "count", "state"],
                "values": [[1645334535000, 3, "on"]],
            },
            fields=(("count", int), ("state", str)),
        )
        assert (row["count"], row["state"]) == (3, "on")
        assert row["validation_errors_report"] is None

    def test_keys_are_matched_regardless_of_surrounding_spaces(self):
        row = _convert_one(
            {
                " name": "T",
                "tags ": {"plant": "F"},
                "fields": ["time", "temp"],
                "values": [[1645334535000, 60.5]],
            },
            fields=(("temp", float),),
            tags=(("plant", str),),
        )
        assert (row["name"], row["temp"], row["plant"]) == ("T", 60.5, "F")
        assert row["validation_errors_report"] is None

    def test_keys_are_case_insensitive(self):
        row = _convert_one(
            {
                "Name": "T",
                "Tags": {"plant": "F"},
                "Type": "Points",
                "FIELDS": ["time", "temp"],
                "Values": [[1645334535000, 60.5]],
            },
            fields=(("temp", float),),
            tags=(("plant", str),),
        )
        assert (row["name"], row["type"], row["temp"], row["plant"]) == ("T", "Points", 60.5, "F")

    def test_missing_type_is_null(self):
        row = _convert_one(
            {
                "name": "T",
                "tags": {"plant": "F"},
                "fields": ["time", "temp"],
                "values": [[1645334535000, 60.5]],
            },
            fields=(("temp", float),),
        )
        assert row["type"] is None
        assert row["validation_errors_report"] is None

    def test_missing_tags_are_read_as_null_and_reported(self):
        row = _convert_one(
            {"name": "T", "fields": ["time", "temp"], "values": [[1645334535000, 60.5]]},
            fields=(("temp", float),),
            tags=(("plant", str),),
        )
        assert row["plant"] is None and row["temp"] == 60.5
        assert "tags" in str(row["validation_errors_report"])

import pytest
from pydantic import ValidationError

from streamdaq.schema.evb.definitions import (
    _VALID_TIME_DIGITS,
    EVBKeyNames,
    _EVBMeasurement,
    _EVBMeasurementType,
    _StreamdaqInternalColumnNames,
)


class TestEVBKeyNames:
    def test_enum_values_are_lowercase(self):
        assert EVBKeyNames.MEASUREMENTS == "measurements"
        assert EVBKeyNames.NAME == "name"
        assert EVBKeyNames.TAGS == "tags"
        assert EVBKeyNames.TYPE == "type"
        assert EVBKeyNames.FIELDS == "fields"
        assert EVBKeyNames.VALUES == "values"


class TestStreamdaqInternalColumnNames:
    def test_enum_values_are_lowercase(self):
        assert _StreamdaqInternalColumnNames.TIME == "time"


class TestEVBMeasurementType:
    def test_pascal_case_values(self):
        assert _EVBMeasurementType.POINTS == "Points"
        assert _EVBMeasurementType.REPORT == "Report"
        assert _EVBMeasurementType.METADATA == "Metadata"
        assert _EVBMeasurementType.STATE == "State"
        assert _EVBMeasurementType.CONFIGURATION == "Configuration"
        assert _EVBMeasurementType.UNKNOWN == "Unknown"


class TestValidTimeDigits:
    def test_value(self):
        assert _VALID_TIME_DIGITS == 13


class TestEVBMeasurement:
    def test_valid_measurement(self):
        measurement = _EVBMeasurement.model_validate(
            {
                "name": "Temp",
                "tags": {"plant": "Factory", "unit_id": "001"},
                "type": "Points",
                "fields": ["time", "temp"],
                "values": [[1645334535000, 60]],
            }
        )
        assert measurement.name == "Temp"

    def test_invalid_measurement_type_raises(self):
        with pytest.raises(ValidationError):
            _EVBMeasurement.model_validate(
                {
                    "name": "Temp",
                    "tags": {"plant": "Factory"},
                    "type": "InvalidType",
                    "fields": ["time"],
                    "values": [[1645334535000]],
                }
            )

    def test_missing_required_fields_raises(self):
        with pytest.raises(ValidationError):
            _EVBMeasurement.model_validate({"name": "X"})


def _measurement(**overrides):
    base = {
        "name": "Temp",
        "tags": {"plant": "Factory"},
        "type": "Points",
        "fields": ["time", "temp"],
        "values": [[1645334535000, 60]],
    }
    base.update(overrides)
    return base


class TestEVBMeasurementValidation:
    def test_keys_are_lowercased_before_validation(self):
        model = _EVBMeasurement.model_validate(
            {
                "NAME": "T",
                "TAGS": {},
                "TYPE": "Points",
                "FIELDS": ["time", "a"],
                "VALUES": [[1645334535000, 1.0]],
            }
        )
        assert model.name == "T"

    def test_non_dict_non_str_measurement_raises(self):
        with pytest.raises(ValidationError, match="instead of JSON-'str' or 'dict'"):
            _EVBMeasurement.model_validate(123)

    def test_time_must_be_first_field(self):
        with pytest.raises(ValidationError, match="first EVB field was found to be 'temp'"):
            _EVBMeasurement.model_validate(
                _measurement(fields=["temp", "time"], values=[[60, 1645334535000]])
            )

    def test_field_and_value_lengths_must_match(self):
        with pytest.raises(ValidationError, match=r"2 values were found for 3 fields"):
            _EVBMeasurement.model_validate(
                _measurement(fields=["time", "a", "b"], values=[[1645334535000, 1.0]])
            )

    def test_time_value_must_have_valid_digit_count(self):
        with pytest.raises(ValidationError, match=r"had 3 digits \(123\) instead of 13 digits"):
            _EVBMeasurement.model_validate(_measurement(fields=["time", "a"], values=[[123, 1.0]]))

    def test_multiple_errors_are_aggregated(self):
        with pytest.raises(ValidationError, match="Also,"):
            _EVBMeasurement.model_validate(_measurement(fields=["temp", "time"], values=[[60, 12]]))


class TestEVBMeasurementOptionalParts:
    def test_type_is_optional(self):
        measurement = _measurement()
        del measurement["type"]
        model = _EVBMeasurement.model_validate(measurement)
        assert model.type is None

    def test_tags_are_required(self):
        measurement = _measurement()
        del measurement["tags"]
        with pytest.raises(ValidationError, match="tags"):
            _EVBMeasurement.model_validate(measurement)

    def test_keys_are_stripped_before_validation(self):
        measurement = {f" {key} ": value for key, value in _measurement().items()}
        model = _EVBMeasurement.model_validate(measurement)
        assert model.name == "Temp"

    def test_values_can_be_of_any_type(self):
        values = [[1645334535000, "on", True, None]]
        model = _EVBMeasurement.model_validate(
            _measurement(fields=["time", "state", "flag", "empty"], values=values)
        )
        assert model.values == values

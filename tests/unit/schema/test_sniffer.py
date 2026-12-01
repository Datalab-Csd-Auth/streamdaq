"""Integration tests for discover_schema — real multiprocessing, no mocking."""

import pathway as pw
import pytest

from streamdaq.schema.evb.definitions import EVBSchema
from streamdaq.schema.evb.mock_generator import EVBMockStream
from streamdaq.schema.sniffer import discover_schema, evb_records

# --- Module-level callables (picklable for multiprocessing spawn) ---


def get_table_function() -> pw.Table:
    return pw.io.python.read(
        EVBMockStream(nof_non_time_fields=6, nof_messages=15, sleep_between_sec=0.0),
        schema=EVBSchema,
    )


class _NeverValidStream(pw.io.python.ConnectorSubject):
    """Emits messages with 14-digit timestamps so on_change guard always rejects."""

    def run(self):
        for _ in range(5):
            self.next(
                measurements=[
                    {
                        "name": "Streamdaq_Demo",
                        "tags": {"plant": "X", "unit_id": "000000"},
                        "type": "Points",
                        "fields": ["time", "a", "b"],
                        "values": [[16453345350000, 1.0, 2.0]],  # 14 digits — invalid
                    }
                ]
            )


def get_table_function_never_valid() -> pw.Table:
    return pw.io.python.read(_NeverValidStream(), schema=EVBSchema)


# --- Tests ---


def _discover(get_table, **kwargs):
    return discover_schema(
        get_table_function=get_table, to_records=evb_records, first_n=1, **kwargs
    )


class TestDiscoverEVBSchema:
    @pytest.mark.filterwarnings("ignore::DeprecationWarning")
    def test_happy_path_discovers_schema(self):
        result = _discover(get_table_function, timeout_seconds=10)

        types = {name: field.type for name, field in result.fields.items()}
        assert types.pop("time") == "int"
        assert (types.pop("plant"), types.pop("unit_id")) == ("str", "str")
        # The mock draws 6 random field names, and two can be the same
        assert 1 <= len(types) <= 6
        assert set(types.values()) == {"float"}

    @pytest.mark.filterwarnings("ignore::DeprecationWarning")
    def test_timeout_on_invalid_source(self):
        with pytest.raises(TimeoutError, match="found no valid record within"):
            _discover(get_table_function_never_valid, timeout_seconds=2)


_USER_STREAM_MODULE = """
import pathway as pw

from streamdaq.schema.evb.definitions import EVBSchema


class UserEVBStream(pw.io.python.ConnectorSubject):
    def run(self):
        for _ in range(10):
            self.next(
                measurements=[
                    {
                        "name": "Streamdaq_Demo",
                        "tags": {"plant": "X"},
                        "type": "Points",
                        "fields": ["time", "reading"],
                        "values": [[1645334535000, 1.0]],
                    }
                ]
            )


def get_user_table():
    return pw.io.python.read(UserEVBStream(), schema=EVBSchema)
"""


class TestSchemaSniffReloadsUserFiles:
    """The sniffer child must reload ``--files`` before deserializing a user-defined callable."""

    @pytest.mark.filterwarnings("ignore::DeprecationWarning")
    def test_discovers_schema_from_a_user_files_callable(self, tmp_path):
        module_path = tmp_path / "user_stream.py"
        module_path.write_text(_USER_STREAM_MODULE)

        from streamdaq.orchestration.utils import load_additional_files

        load_additional_files(str(tmp_path))
        import streamdaq_user_files_user_stream as user_module

        result = _discover(user_module.get_user_table, timeout_seconds=10, files_path=str(tmp_path))

        types = {name: field.type for name, field in result.fields.items()}
        assert types == {"time": "int", "reading": "float", "plant": "str"}

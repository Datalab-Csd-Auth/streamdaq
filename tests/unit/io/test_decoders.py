"""Decoders turn one raw compact message into its records; `@decoder` registers a custom one."""

import json

import pytest

from streamdaq.custom import decoder
from streamdaq.io.decoders import DECODER_REGISTRY, decode_evb


@pytest.fixture(autouse=True)
def isolate_decoder_registry():
    snapshot = dict(DECODER_REGISTRY)
    yield
    DECODER_REGISTRY.clear()
    DECODER_REGISTRY.update(snapshot)


class TestDecodeEvb:
    def test_each_values_row_is_a_record_with_its_tags(self):
        message = {
            "measurements": [
                {
                    "name": "T",
                    "tags": {"plant": "F"},
                    "fields": ["time", "temp"],
                    "values": [[1, 20.5], [2, 21.0]],
                },
                {"name": "H", "tags": {}, "fields": ["time", "hum"], "values": [[3, 40]]},
            ]
        }
        assert decode_evb(json.dumps(message)) == [
            {"time": 1, "temp": 20.5, "plant": "F"},
            {"time": 2, "temp": 21.0, "plant": "F"},
            {"time": 3, "hum": 40},
        ]

    def test_keys_are_matched_loosely_and_tags_are_optional(self):
        message = {"measurements": [{" Fields ": ["time"], "VALUES": [[1]]}]}
        assert decode_evb(json.dumps(message).encode()) == [{"time": 1}]

    @pytest.mark.parametrize("data", ["{bad", '{"no_measurements": []}'])
    def test_an_unreadable_message_raises(self, data):
        with pytest.raises(Exception):
            decode_evb(data)

    def test_it_is_registered_as_evb(self):
        assert DECODER_REGISTRY["evb"] is decode_evb


class TestDecoderDecorator:
    def test_registers_under_the_given_name(self):
        @decoder(name="csv_line")
        def _csv_line(data):
            time, temp = data.split(",")
            return [{"time": int(time), "temp": float(temp)}]

        assert DECODER_REGISTRY["csv_line"]("1,20.5") == [{"time": 1, "temp": 20.5}]

    def test_defaults_to_the_function_name(self):
        @decoder()
        def my_format(data):
            return []

        assert "my_format" in DECODER_REGISTRY

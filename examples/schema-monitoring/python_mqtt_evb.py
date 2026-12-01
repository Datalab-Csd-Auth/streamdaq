"""Validates compact (EVB) messages from MQTT against a hybrid schema contract.

Uses the MQTT broker and producers of the `evb-mqtt` project, in the same parent folder as this
repository (`../evb-mqtt` from the repository root). The schema declares `time` and the `plant`
and `unit_id` tags; sniffing adds the numeric fields of the first 5 valid messages. Results go to
`mqtt_evb_window.jsonl` and schema errors to `mqtt_evb_schema_alerts.jsonl`.

Usage: python python_mqtt_evb.py   (Ctrl+C to stop)
"""

import pathway as pw

from streamdaq.checks import WindowDataQualityCheck
from streamdaq.io.sources import MqttSource
from streamdaq.measures import Count, Mean
from streamdaq.schema.config import SchemaConfig
from streamdaq.sessions import Session
from streamdaq.tasks import Task

MQTT_URI = "mqtt://127.0.0.1:1883"
TOPIC = "evb/data"


def main():
    source = MqttSource({"uri": MQTT_URI, "topic": TOPIC, "data_type": "compact"})
    task = Task(
        name="evb_mqtt",
        input=source,
        output=pw.io.jsonlines.write,
        output_kwargs={"filename": "mqtt_evb.jsonl"},
        windowby_column="time",
        schema_config=SchemaConfig(
            schema={"time": "int", "plant": "str", "unit_id": "str"},
            sniff={"first_n": 5},
        ),
    )
    task.add_window_checks(
        WindowDataQualityCheck("messages", Count("time"), ">= 5"),
        # `lonely_rhino` is one of the static producer's fields, found by sniffing
        WindowDataQualityCheck("mean_lonely_rhino", Mean("lonely_rhino", precision=2)),
        window=pw.temporal.tumbling(duration=10_000),  # `time` is in milliseconds
    )

    # `clear=True` sniffs a fresh contract on every run
    session = Session(tasks=[task], clear=True).start()
    print(f"Reading '{TOPIC}'; results in mqtt_evb_window.jsonl")
    print("Schema errors go to mqtt_evb_schema_alerts.jsonl")
    print("Press Ctrl+C to stop.")
    try:
        task._pw_process.join()
    except KeyboardInterrupt:
        pass
    finally:
        session.gracefully_kill(timeout_seconds=5)


if __name__ == "__main__":
    main()

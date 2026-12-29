import pathway as pw

from streamdaq.checks import InRange
from streamdaq.io.sources import MqttSource
from streamdaq.sessions.base import Session
from streamdaq.tasks.base import Task


def main():
    # Unpacks the EVB messages into rows and columns. Without a "schema", it's inferred from the
    # first messages when the task starts
    source = MqttSource(
        {
            "connector_params": {"uri": "mqtt://127.0.0.1:1883", "topic": "evb/data"},
            "data_type": "compact",
            "decoder": "evb",
        }
    )

    # Let's perform a simple check: Ensure time is within a valid range
    check = InRange(
        name="valid_time",
        column="time",
        low=0,
        high=9000000000000,
        inclusive_low=True,
        inclusive_high=True,
    )

    # The Task will read from MQTT, parse the EVB, perform the check, and write to JSONL
    task = Task(
        name="mqtt_reader_task",
        input=source,
        output=pw.io.jsonlines.write,
        output_kwargs={"filename": "output.jsonl"},
    ).add_instant_checks(check)

    session = Session(tasks=[task], name="mqtt_session")
    print("Starting session... Validated streaming output will be written to output.jsonl")
    print("Press Ctrl+C to stop.")

    # Start the pathway streaming engine
    session.start()


if __name__ == "__main__":
    main()

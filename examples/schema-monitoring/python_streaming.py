"""Validates a never-ending stream of events and appends each schema error as it arrives.

Usage: python python_streaming.py
"""

import pathway as pw
from producer import EVENTS_DIR, produce_forever

from streamdaq.io.sources import JsonlinesSource
from streamdaq.schema.config import SchemaConfig
from streamdaq.sessions import Session
from streamdaq.tasks import Task, TaskOutput


def main():
    EVENTS_DIR.mkdir(exist_ok=True)

    source = JsonlinesSource(
        {
            "path": str(EVENTS_DIR),
            "mode": "streaming",
            "object_pattern": "*.jsonl",
        }
    )
    errors_filename = "errors_streaming.jsonl"
    # errors_only writes the schema alerts to its filename with a `_schema_alerts` suffix
    alerts_filename = "errors_streaming_schema_alerts.jsonl"
    task = Task(
        name="sensors_streaming",
        input=source,
        # Only the errors are kept; the main results and their copy of the alerts are dropped
        output=TaskOutput(
            meta_stream=pw.io.null.write,
            errors_only=pw.io.jsonlines.write,
            errors_only_kwargs={"filename": errors_filename},
        ),
        windowby_column="timestamp",
        schema_config=SchemaConfig(
            schema={"timestamp": "int", "sensor": "str", "temperature": "float"},
        ),
    )

    # `clear=True` starts from a fresh contract on every run
    session = Session(tasks=[task], clear=True).start()
    print(f"Producing events; schema errors go to {alerts_filename}")
    print("Press Ctrl+C to stop.")
    try:
        produce_forever()
    except KeyboardInterrupt:
        pass
    finally:
        session.gracefully_kill(timeout_seconds=5)


if __name__ == "__main__":
    main()

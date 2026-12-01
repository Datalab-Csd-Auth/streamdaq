"""Validates one batch of events against a declared schema and writes the schema errors.

Usage: python python_static.py
"""

import itertools
from pathlib import Path

import pathway as pw
from producer import write_batch

from streamdaq.io.sources import JsonlinesSource
from streamdaq.schema.config import SchemaConfig
from streamdaq.sessions import Session
from streamdaq.tasks import Task, TaskOutput

EVENTS_DIR = Path("events_static")


def main():
    write_batch(0, itertools.count(1), EVENTS_DIR)

    source = JsonlinesSource(
        {
            "path": str(EVENTS_DIR),
            "mode": "static",
        }
    )
    errors_filename = "errors_static.jsonl"
    # errors_only writes the schema alerts to its filename with a `_schema_alerts` suffix
    alerts_filename = "errors_static_schema_alerts.jsonl"
    task = Task(
        name="sensors_static",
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
    task._pw_process.join()
    session.gracefully_kill(timeout_seconds=5)
    print(f"Schema errors written to {alerts_filename}")


if __name__ == "__main__":
    main()

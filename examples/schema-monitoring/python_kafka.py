"""Validates the events of a Kafka topic and appends each schema error as it arrives.

Usage: python python_kafka.py   (run kafka_producer.py alongside it)
"""

import pathway as pw

from streamdaq.io.sources import KafkaSource
from streamdaq.schema.config import SchemaConfig
from streamdaq.sessions import Session
from streamdaq.tasks import Task, TaskOutput

# Same as in kafka_producer.py, which needs a Kafka client this script doesn't
BOOTSTRAP_SERVERS = "localhost:9092"
TOPIC = "sensors"


def main():

    source = KafkaSource(
        {
            "rdkafka_settings": {
                "bootstrap.servers": BOOTSTRAP_SERVERS,
                "auto.offset.reset": "earliest",
            },
            "topic": TOPIC,
        }
    )
    errors_filename = "errors_kafka.jsonl"
    # errors_only writes the schema alerts to its filename with a `_schema_alerts` suffix
    alerts_filename = "errors_kafka_schema_alerts.jsonl"
    task = Task(
        name="sensors_kafka",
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
    print(f"Reading '{TOPIC}'; schema errors go to {alerts_filename}")
    print("Press Ctrl+C to stop.")
    try:
        task._pw_process.join()
    except KeyboardInterrupt:
        pass
    finally:
        session.gracefully_kill(timeout_seconds=5)


if __name__ == "__main__":
    main()

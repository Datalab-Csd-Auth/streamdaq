"""Sends the same sensor events to a Kafka topic, in a loop.

Needs `kafka-python-ng` (`pip install kafka-python-ng`) and a broker on localhost:9092.
"""

import itertools
import json
import time

from kafka import KafkaProducer
from producer import EVENTS, SECONDS_BETWEEN_BATCHES

BOOTSTRAP_SERVERS = "localhost:9092"
TOPIC = "sensors"


def main():
    producer = KafkaProducer(bootstrap_servers=BOOTSTRAP_SERVERS)
    print(f"Sending a batch of events to '{TOPIC}' every {SECONDS_BETWEEN_BATCHES}s.")
    print("Press Ctrl+C to stop.")

    timestamps = itertools.count(1)
    try:
        while True:
            for event in EVENTS:
                message = json.dumps({"timestamp": next(timestamps), **event})
                producer.send(TOPIC, message.encode("utf-8"))
            producer.send(TOPIC, b"this is not json")  # malformed
            producer.flush()
            time.sleep(SECONDS_BETWEEN_BATCHES)
    except KeyboardInterrupt:
        pass
    finally:
        producer.close()


if __name__ == "__main__":
    main()

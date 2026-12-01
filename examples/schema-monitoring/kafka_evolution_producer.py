"""Sends sensor events whose schema grows over time, to show schema evolution.

For the first 15 s the events have the declared fields only. Then `humidity` (a number)
appears, and after 30 s `firmware` (text) too.

Needs `kafka-python-ng` (`pip install kafka-python-ng`) and a broker on localhost:9092.
"""

import json
import random
import time

from kafka import KafkaProducer

BOOTSTRAP_SERVERS = "localhost:9092"
TOPIC = "sensors_evolution"
PHASE_SECONDS = 15


def make_event(sensor: str, elapsed: float) -> dict:
    event = {
        "timestamp": int(time.time() * 1000),
        "sensor": sensor,
        "temperature": round(random.uniform(18, 26), 1),
    }
    if elapsed >= PHASE_SECONDS:
        event["humidity"] = random.randint(30, 70)
    if elapsed >= 2 * PHASE_SECONDS:
        event["firmware"] = "v1.2"
    return event


def main():
    producer = KafkaProducer(bootstrap_servers=BOOTSTRAP_SERVERS)
    print(f"Sending two events per second to '{TOPIC}'. Press Ctrl+C to stop.")

    start = time.monotonic()
    fields = None
    try:
        while True:
            elapsed = time.monotonic() - start
            for sensor in ("s1", "s2"):
                event = make_event(sensor, elapsed)
                producer.send(TOPIC, json.dumps(event).encode("utf-8"))
            if list(event) != fields:
                fields = list(event)
                print(f"[{elapsed:4.0f}s] events now have: {', '.join(fields)}")
            producer.flush()
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        producer.close()


if __name__ == "__main__":
    main()

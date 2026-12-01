"""Writes the same sensor events to the `events/` folder as JSON Lines files, in a loop.

Run it on its own to feed the API example, or import it from the Python examples.
"""

import itertools
import json
import os
import time
from pathlib import Path

EVENTS_DIR = Path("events")
SECONDS_BETWEEN_BATCHES = 1

EVENTS = [
    {"sensor": "s1", "temperature": 21.5},  # valid
    {"sensor": "s2", "temperature": 22},  # valid: an int is a valid float
    {"sensor": "s1"},  # missing temperature
    {"sensor": "s2", "temperature": None},  # null temperature
    {"sensor": "s1", "temperature": "hot"},  # wrong type
    {"sensor": "s2", "temperature": 23.0, "humidity": 40},  # unexpected field
]


def write_batch(batch: int, timestamps: itertools.count, events_dir: Path = EVENTS_DIR) -> None:
    """Writes one file with every event, plus a line that is not JSON."""
    events_dir.mkdir(exist_ok=True)
    lines = [json.dumps({"timestamp": next(timestamps), **event}) for event in EVENTS]
    lines.append("this is not json")  # malformed

    # Write under a hidden name, then rename, so the reader never sees a half-written file
    tmp_path = events_dir / f".batch_{batch}.tmp"
    tmp_path.write_text("\n".join(lines) + "\n")
    os.replace(tmp_path, events_dir / f"batch_{batch}.jsonl")


def produce_forever() -> None:
    timestamps = itertools.count(1)
    for batch in itertools.count():
        write_batch(batch, timestamps)
        time.sleep(SECONDS_BETWEEN_BATCHES)


if __name__ == "__main__":
    print(f"Writing a batch of events to '{EVENTS_DIR}/' every {SECONDS_BETWEEN_BATCHES}s.")
    print("Press Ctrl+C to stop.")
    try:
        produce_forever()
    except KeyboardInterrupt:
        pass

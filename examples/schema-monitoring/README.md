# Schema monitoring examples

Every example reads the same sensor events, declared as
`{"timestamp": "int", "sensor": "str", "temperature": "float"}`. Each batch has two valid
events and one of each problem: a missing field, a null, a wrong type, an unexpected field and
a line that is not JSON.

Run everything from this folder:

```bash
cd examples/schema-monitoring
```

## Python

```bash
python python_static.py       # one batch; errors in errors_static_schema_alerts.jsonl
python python_streaming.py    # a batch every second; errors in errors_streaming_schema_alerts.jsonl
```

## Kafka

Start the broker from the `streamdaq-kafka` project, which sits in the same parent folder as this
repository (`../streamdaq-kafka` from the repository root), on `localhost:9092`:

```bash
docker compose -f ../../../streamdaq-kafka/docker-compose.yml up -d
```

Then, in two terminals:

```bash
python kafka_producer.py      # needs kafka-python-ng; ../../../streamdaq-kafka/.venv has it
python python_kafka.py        # errors in errors_kafka_schema_alerts.jsonl
```

The producer sends the same events to the `sensors` topic every second. Stream DaQ reads the
topic from its start, so earlier messages are validated too.

The same through the REST API, with `api_kafka_tasks.json`: a declared schema, new fields added
to it after 3 records, alerts with the raw record, and instant and window checks:

```bash
streamdaq serve --clear
curl -X POST http://127.0.0.1:8080/api/v1/bulk_create \
  -H "Content-Type: application/json" -d @api_kafka_tasks.json
```

Schema errors go to `api_kafka_schema_alerts.jsonl`, check results to `api_kafka.jsonl` and
`api_kafka_window.jsonl`.

## Schema evolution with Kafka

`kafka_evolution_producer.py` sends events whose schema grows: the declared fields first, then
`humidity` (a number) after 15 s, then `firmware` (text) after 30 s. The task in
`api_kafka_evolution_tasks.json` uses the custom policy in `evolution_policies.py`, which adds new
numeric fields and keeps everything else pending. Results go to Kafka topics, so every alert is kept
across the hot-swap.

In four terminals, with the Kafka broker running:

```bash
streamdaq serve --clear --files evolution_policies.py
curl -X POST http://127.0.0.1:8080/api/v1/bulk_create \
  -H "Content-Type: application/json" -d @api_kafka_evolution_tasks.json
../../../streamdaq-kafka/.venv/bin/python kafka_evolution_producer.py
../../../streamdaq-kafka/.venv/bin/python ../../../streamdaq-kafka/consumer.py --topic-pattern '^evolution_results.*'
```

What you should see:

- **`humidity` is added.** It produces `unexpected` alerts (contract v1) on
  `evolution_results_schema_alerts` until it has been seen 5 times (`after_n`). Then the
  policy accepts it: the task is hot-swapped to contract v2, the rows on `evolution_results` get a
  `humidity` column and `"contract_version": 2`, and its alerts stop.
- **`firmware` stays pending.** The policy only accepts numbers, so it keeps producing alerts on
  `evolution_results_schema_alerts`, and the contract stays at v2.

The task reads the topic from its start, so a second run also sees the first run's events. Delete
the `sensors_evolution` and `evolution_results*` topics, or rename them, to start clean.

## MQTT with compact (EVB) data

Uses the MQTT broker and EVB producers of the `evb-mqtt` project, which sits in the same parent
folder as this repository (`../evb-mqtt` from the repository root). Its
static producer publishes valid EVB messages to `evb/data` every second, always with the same 15
numeric fields (`lonely_rhino`, `hyped_koala`, ...) and the `plant` and `unit_id` tags.

The task uses a **hybrid** contract: it declares `time`, `plant` and `unit_id`, and sniffs the
numeric fields from the first 5 valid records.

```bash
docker compose -f ../../../evb-mqtt/docker-compose.yml up -d mqtt-broker producer
python python_mqtt_evb.py      # window results in mqtt_evb_window.jsonl, errors in mqtt_evb_schema_alerts.jsonl
```

Or through the REST API, with `streamdaq serve --clear` running:

```bash
curl -X POST http://127.0.0.1:8080/api/v1/bulk_create \
  -H "Content-Type: application/json" -d @api_mqtt_evb_tasks.json
```

With only the static producer there are no alerts. To see some, add the corrupting producer, which
uses random field names and sometimes shuffles the fields or breaks the timestamp:

```bash
docker compose -f ../../../evb-mqtt/docker-compose.yml run --rm producer python -u producer.py
```

Its messages give one alert each, with `missing` for every sniffed field and `unexpected` for every
random one, or `evb_structure` when `time` isn't the first field or has the wrong number of digits.
The valid messages keep flowing to the checks.

Start the task **before** the corrupting producer: sniffing uses the first valid records it sees,
and records with random field names would give a contract without `lonely_rhino` as a required
field, which the
window check uses (the task then stops with an error saying so). MQTT can't replay, so the sniffed
messages themselves are not processed by the task.

## REST API

In three terminals:

```bash
streamdaq serve --clear     # 1. the server; --clear forgets contracts from earlier runs
python producer.py          # 2. a batch of events every second
curl -X POST http://127.0.0.1:8080/api/v1/bulk_create \
  -H "Content-Type: application/json" -d @api_tasks.json   # 3. the tasks
```

| Task | Schema errors in | What it shows |
|---|---|---|
| `sensors_full` | `api_full_schema_alerts.jsonl` | Every kind of error. |
| `sensors_evolving` | `api_evolving_schema_alerts.jsonl` | After `humidity` has been seen 3 times, the schema gains it, the task is hot-swapped, and `humidity` errors stop. Only the first 5 `malformed` lines are alerted. |

The valid events, with the `valid_temperature` check, go to `api_<task>.jsonl`.

Each violation kind has its own settings under `schema_config.on_violations`, keyed `on_` and the
kind (e.g. `on_unexpected`): `alert` limits the alerts (`how_many`, `reset`), and `evolve` (for
`on_missing`, `on_unexpected` and `on_type_mismatch`) evolves the schema once `after_n` violations are counted and a rule in `policies` says so. Rules
are checked from top to bottom, and the first one that matches decides. A rule either has an
`action` (`evolve` or `deny`) or calls a custom policy registered in a file and loaded with
`--files`:

```python
# my_policies.py
from streamdaq.custom import schema_policy


@schema_policy("numeric_fields_only")
def numeric_fields_only(violation, contract):
    # True evolves, False keeps it pending, None lets the next rule decide
    return violation.observed_type in ("int", "float")
```

```bash
streamdaq serve --clear --files my_policies.py
```

Then use `{"custom": "numeric_fields_only"}` in a rule. Evolution only runs under
`streamdaq serve`.

Delete the `events/` folder between runs to start from an empty stream.

# One input path

Every input is read as raw JSON and parsed by Stream DaQ, the same way for native data, compact (EVB) data and schema-monitored tasks. This page explains the design, what it gains and costs, and what changes for users.

## Before

There were three ways to turn messages into rows:

| Data | How it was read |
|---|---|
| Native | The typed Pathway schema was passed to the connector (`pw.io.kafka.read(..., format="json", schema=...)`), and Pathway parsed the JSON. |
| Compact (EVB) | The connector read `EVBSchema` (one `measurements` JSON column). Several Pathway steps then validated each message with pydantic, lowercased the keys, flattened the readings and read each column by name (`convert_raw_evb_to_native_format`). |
| Schema monitored | The connector read raw messages, and `split()` in `schema/validation.py` decoded and validated them with msgspec. |

So the same message could be read three different ways, and every fix had to be made in each of them.

## Now

Every source reads each message as **raw JSON text in a `data` column**:

| Source | Reads |
|---|---|
| `jsonlines` | each line, with `pw.io.plaintext.read` |
| `kafka`, `mqtt` | each payload, with `format="raw"` |
| custom `@source` | whatever the function returns, which must have a `data` column |

Then, in one place (`BaseSource.parse()` in `io/sources/base.py`):

```
raw `data` → schema contract (declared or sniffed) → split() → typed rows → post_transform (custom compact sources) → checks
```

- **Without `schema_config`** (`BaseSource.__call__`): the contract is the input's `schema` param, or sniffed from the first valid message. Records that don't conform are **dropped**, and fields outside the contract are left out.
- **With `schema_config`** (`Task.__read_monitored`): the contract is the Session's versioned one. Records that don't conform become **alerts**, and fields outside the contract are `unexpected` violations.


## Pros

1. **One path to maintain.** A fix to parsing now applies everywhere.
2. **Compact data is about 4.5x faster** (see Benchmark): one Python call per message replaces several Pathway steps with Python calls per row.
3. **Schema monitoring works for custom sources,** native and compact, including `post_transform`. Before, they couldn't be monitored at all.
4. **Native sources don't need a `schema`.** Without one, it is sniffed from the first message, as compact data already was.
5. **The same behavior for native and compact data:** fields matched by name, EVB keys matched regardless of case and spaces, the same type rules.

## Cons

1. **Native data is about 4.5x slower** (see Benchmark): JSON is decoded in a Python function per message instead of in Pathway's Rust parser. About 85k rows/s per task is still far above typical MQTT or Kafka sensor rates, but it matters for very high-volume native streams.
2. **Breaking changes for users** (see Migration):
   - custom `@source` functions must return raw messages in a `data` column;
   - compact rows lose the `name`, `type` and `validation_errors_report` columns;
   - `ValidatableEVBSchema` is no longer exported;
   - the `"bytes"` schema type is gone (`"json"` is new).
3. **Bad records are dropped with no log** without schema monitoring.
4. **Pathway schema features are lost** for these sources: `primary_key`, `default_value` and the other options of a `pw.Schema` have no equivalent in the contract.

## Benchmark

100,000 rows from a static JSON Lines file, one machine, one Pathway worker, 3 runs each; times include Pathway startup. "Unified" runs the same `split()` that monitored tasks use. Compact data is 20,000 EVB messages of 5 readings each.

| Data | Before (typed read) | Unified (raw `data` + `split()`) | Change |
|---|---|---|---|
| Native JSON | 0.26 s, ~380k rows/s | 1.15 s, ~85k rows/s | ~4.5x slower |
| Compact EVB | 4.6 s, ~22k rows/s | 1.0 s, ~95k rows/s | ~4.5x faster |

Both paths validate EVB with the same pydantic model (`_EVBMeasurement`), so the compact speed-up doesn't come from skipping checks: it comes from fewer Pathway steps and fewer Python calls per row.

## Migration

**Custom sources.** Return the raw messages instead of a typed table:

```python
# before
return pw.io.mqtt.read(uri=uri, topic=topic, format="json", schema=EVBSchema)
# now
return pw.io.mqtt.read(uri=uri, topic=topic, format="raw")
```

A Python connector emits one `data` column with each message as JSON text:

```python
class Sensors(pw.io.python.ConnectorSubject):
    def run(self):
        for event in read_my_events():
            self.next(data=json.dumps(event))

@source(name="python_sensors")
def python_sensors():
    return pw.io.python.read(Sensors(), schema=pw.schema_from_types(data=str))
```

A function that still returns a typed table fails at start with a clear `TypeError`. `post_transform` keeps working, and now also runs with schema monitoring.

**Compact data consumers.** Results no longer have `name`, `type` or `validation_errors_report`. To find invalid messages, turn on schema monitoring and read the `_schema_alerts` output.

**Imports.** `from streamdaq.schema import ValidatableEVBSchema` fails. Validate a measurement with `_EVBMeasurement.model_validate(...)` instead, or rely on Stream DaQ's own validation.

**Schemas.** Replace `"bytes"` with `"str"` or `"json"`.

## Follow-ups

- **Plain functions as `input=`:** run them on the one input path too, so the Python API can use schema monitoring without a source class.
- **Faster native decoding:** batch the per-message calls, or a Rust validator (PyO3), if a deployment needs more than about 85k native rows/s per task.

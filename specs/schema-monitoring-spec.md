# Schema monitoring, inference and evolution

## Problem

Without schema monitoring, a record that doesn't match the task's schema is dropped. Stream DaQ never reports it: there is no alert, no count, and no way to react when a producer changes its payload.

Schema conformance is a data quality matter, so schema monitoring is a check, added to a task like the instant and window checks.

## Goals

1. **No initial schema required.** Stream DaQ can work when the user provides no schema at startup; the schema is then inferred from the first records.
2. **Schema monitoring is opt-in.** Where the schema comes from (declared or inferred) and whether it is monitored are independent choices.
3. **Detect and alert.** Every schema violation is detected and alerted on, with per-violation settings that keep the number of alerts under control.
4. **Evolve.** The schema can evolve for selected violations, under user-defined policies.

## Overview

A task's schema goes through up to three steps. Only the first always happens:

| Step | What it does | Turned on by | Section |
|---|---|---|---|
| **1. Get a schema** | Declared by the user, or inferred from the first records | always | The schema |
| **2. Monitor** | Checks every record against the schema, and alerts on violations | a `SchemaCheck` on the task | Monitoring |
| **3. Evolve** | Changes the schema when enough violations match a policy | `evolve` settings in the `SchemaCheck`, under `streamdaq serve` | Evolution |

Where the schema comes from and whether it is monitored are independent choices. Monitoring changes what happens to the data:

| | Monitoring off | Monitoring on |
|---|---|---|
| Nonconforming records | dropped | alerted |
| Fields outside the schema | left out | `unexpected` violation |
| Schema changes | none | the schema can evolve (see Evolution) |

Terms used below:

| Term | Meaning |
|---|---|
| **Contract** | The schema a task runs with, plus its version. |
| **Violation** | One way a record doesn't match the contract, e.g. a missing field. |
| **Alert** | The output row that reports a record's violations. |
| **Policy** | A condition under which a violation may change the contract. |

## The schema

### Declared or inferred

`schema` and `infer_schema` describe the data, so they are input params:

```json
"input": {"type": "mqtt", "params": {"uri": "...", "topic": "sensors", "infer_schema": {"sample_size": 10}}}
```

| Param | Default | Meaning |
|---|---|---|
| `schema` | none | The declared schema (see Declared schema). |
| `infer_schema` | `{"sample_size": 50, "timeout_seconds": 20}` | The inference settings (see Inferred schema), `{"sample_size": ..., "timeout_seconds": ...}`; a missing setting takes its default. Without a `schema`, the schema is always inferred (on inputs that read untyped). |

| `schema` | `infer_schema` | Schema |
|---|---|---|
| given | absent | declared |
| none | absent | inferred with the defaults |
| none | settings | inferred with the given settings |
| given | given | error when the source is created |

Also rejected when the source is created: an unknown setting, and `infer_schema` on an input that can't read untyped.

The same params are used from Python: `MqttSource({"uri": ..., "topic": ..., "infer_schema": {"sample_size": 10}})`.

### Declared schema

Every field has the same fixed form, an object with exactly three keys:

```json
"schema": {
  "timestamp": {"type": "int", "required": true, "nullable": false},
  "temperature": {"type": "float", "required": true, "nullable": false},
  "note": {"type": "str", "required": false, "nullable": true}
}
```

| Key | Meaning |
|---|---|
| `type` | `int`, `float`, `str`, `bool` or `json`. |
| `required` | The key must be present in every record. |
| `nullable` | When present, the value may be `null`. |

All three keys are mandatory. A string shorthand (`"timestamp": "int"`), a missing key and an unknown key are rejected, so a schema has one way to be written. From Python, the same dict or a `SchemaContract(fields={name: SchemaField(...)})` is accepted.

Users declare schemas with Stream DaQ's own `SchemaContract` (or its dict form), never a `pw.Schema`, so they don't need to import Pathway at all. The contract is turned into a `pw.Schema` internally.

### Inferred schema

- It runs when a task without a contract starts, before its worker: the input is read in a separate process, and the inferred contract is given to the task.
- Stream DaQ collects up to `sample_size` **valid** records. Invalid ones (malformed JSON, non-objects, messages the decoder can't read) are skipped. Compact messages are unpacked by the decoder first, so each values row is one sample.
- Sampling stops at `sample_size`, at `timeout_seconds`, or when a finite input ends. The records collected so far are used; with none, the task fails to start.
- The samples are merged:
  - a field is required only if every sample has it;
  - a `null` value makes the field nullable; a field that is only ever `null` is a nullable `json`;
  - `int` and `float` merge into `float`;
  - `bool` never merges with `int`; incompatible types merge into `json`;
  - nested values are `json`.
- Inference works the same with and without a `SchemaCheck`.
- The sampled records may not be processed by the task when the input can't replay them (MQTT).

### Supported inputs

Monitoring and inference need the input's messages before they are parsed, so they need a source that can read them untyped (`read_untyped`).

| Input | Reads untyped | Inference | `SchemaCheck` | Compact data |
|---|---|---|---|---|
| `kafka`, `mqtt`, `jsonlines` | ✅ | ✅ | ✅ | ✅ |
| Custom `@source(parse=True)` | ✅ | ✅ | ✅ | ✅ |
| `parquet`, `python_connector`, custom `@source()` | ❌ | ❌ | ❌ | ❌ |

Using a feature an input doesn't support is an error when the task (or the source) is created. Without a `schema`, an input that can't read untyped keeps the columns its connector returns.

### Compact data

Compact data needs unpacking into records before it can be parsed. It is set on the input with `"data_type": "compact"` and a `decoder`:

```json
"input": {"type": "mqtt", "params": {"uri": "...", "topic": "evb", "data_type": "compact", "decoder": "evb"}}
```

- A decoder describes how to flatten one compact message into records: it takes the message (`str` or `bytes`) and returns its records as a list of dicts. `evb` is built in: one record per values row, with the measurement's tags as fields.
- Custom decoders are registered with `@decoder(name=...)` from `streamdaq.custom`.
- A message the decoder can't read is dropped silently, or alerted as `malformed` under a `SchemaCheck`.

### Custom sources

```python
from streamdaq.custom import source

@source(name="SensorLines", parse=True)
def sensor_lines(path):
    return pw.io.plaintext.read(path=path)   # text lines; Stream DaQ parses them
```

| `parse` | The function returns | Stream DaQ |
|---|---|---|
| `False` (default) | a table with its columns | uses it as is: no inference, no `SchemaCheck`, no compact data |
| `True` | the incoming messages as text, one per row in a `data` column | parses them with the contract, so the schema can be inferred and monitored, and compact data unpacked via the payload's `data_type` and `decoder` |

Error messages name the custom source by its registered name.

## Monitoring

### Turning it on

Schema monitoring is a `SchemaCheck`. In the API it's the task's `schema_check` section, next to `instant_checks` and `window_checks_config`:

```json
"schema_check": {
  "include_raw": false,
  "on_violations": {
    "on_missing": {"alert": {"how_many": 10}},
    "on_malformed": {"alert": {"how_many": 50, "reset": {"every_seconds": 3600}}},
    "on_null_not_allowed": {"alert": false}
  }
}
```

From Python, it's added like any other check:

```python
task = Task(input=MqttSource({...}), output=...)
task.add_checks(InRange(name="temperature_ok", column="temperature", low=-30, high=50), SchemaCheck())
```

| Setting | Default | Meaning |
|---|---|---|
| `include_raw` | `false` | Add the nonconforming record (or the message text, when it isn't a record) to each alert. |
| `on_violations` | `{}` | Per-violation behavior, keyed `on_` and the kind, e.g. `on_missing`. A kind that isn't listed uses the defaults. |

- Monitoring is on when the task has a `SchemaCheck`; `"schema_check": {}` turns it on with the defaults.
- A task has at most one `SchemaCheck`.
- A task with only a `SchemaCheck` and no other checks is valid.
- Unknown keys are rejected, so a misspelt or renamed setting isn't silently ignored.

### Violations

| Violation | Meaning | Can evolve |
|---|---|---|
| `missing` | A required field is absent. | ✅ |
| `unexpected` | A field not in the contract, with the type it has in `got`. | ✅ |
| `type_mismatch` | Wrong type, with `expected` and `got`. `bool` is never `int`; an `int` is a valid `float`. | ✅ |
| `null_not_allowed` | `null` in a non-nullable field. | ❌ |
| `malformed` | The message isn't valid JSON, or the decoder can't read it (compact). | ❌ |
| `not_an_object` | The message is JSON, but not an object (native). | ❌ |

### Alerts

Each violating record produces at most one alert, listing its issues:

```json
{"issues": [{"field": "humidity", "kind": "type_mismatch", "expected": "float", "got": "str"}],
 "raw": {"humidity": "high"},
 "_streamdaq_metadata": {"task_name": "sensors", "task_version": 2, "contract_version": 2}}
```

`raw` is added only with `include_raw`.

Each kind of violation has its own `alert` settings in `on_violations` (default: `{"how_many": 0, "reset": "on_evolution"}`):

| Setting | Default | Meaning |
|---|---|---|
| `how_many` | `0` | How many alerts to produce before going quiet. `0` means every violation is alerted. |
| `reset` | `"on_evolution"` | When the count starts over: `"on_evolution"`, `"never"` or `{"every_seconds": N}` (wall-clock time). |

`"alert": false` disables alerts for that kind.

How the counting works:

- `how_many` is counted **per kind and field** (per kind for `malformed` and `not_an_object`). An issue whose count is exhausted is left out of the alert; if every issue of a record is left out, no alert is produced.
- The counts live in the worker's memory, so they start over whenever the task restarts or is hot-swapped. `"never"` therefore behaves like `"on_evolution"`; both only mean "not on a timer".

### Outputs

| Output | Instant results | Window results | Schema alerts |
|---|---|---|---|
| plain writer (`filename: "q.jsonl"`) | `q.jsonl` | `q_window.jsonl` | `q_schema_alerts.jsonl` |
| `TaskOutput.meta_stream` | ✅ | `_window` suffix | `_schema_alerts` suffix |
| `TaskOutput.valid_only` | rows where every check passed | `_window` suffix | — |
| `TaskOutput.errors_only` | rows where a check failed | `_window` suffix | `_schema_alerts` suffix |

## Evolution

### Turning it on

Evolution only happens under `streamdaq serve`, which hot-swaps the task onto its next contract. In a session started from Python, a `SchemaCheck` with `evolve` alerts as usual, and the schema never changes.

An entry in `on_violations` gets an `evolve` section, next to `alert`. Only `on_missing`, `on_unexpected` and `on_type_mismatch` can have one:

```json
"schema_check": {
  "on_violations": {
    "on_missing": {
      "evolve": {"after_n": 100, "policies": [{"field": "debug_.*"}]}
    },
    "on_unexpected": {
      "evolve": {"after_n": 3, "policies": [{"field": "sensor_.*", "observed": ["numeric"]}]}
    },
    "on_type_mismatch": {
      "evolve": {"after_n": 5, "policies": [{"expected": ["int"], "observed": ["float"]}]}
    }
  }
}
```

| Setting | Required | Meaning |
|---|---|---|
| `after_n` | yes, `>= 1` | How many violations of one field are counted before the policies are asked. |
| `policies` | yes, non-empty | The policies (see Policies). The schema evolves if any of them matches. |

Without `evolve` (the default), a violation never evolves the schema. With `"alert": false`, violations still count towards `evolve`.

### What changes per kind

| Kind | Change | Counting |
|---|---|---|
| `unexpected` | The field is added as optional, with the observed type. It's nullable if a `null` was seen, and `json` if only `null` was. | total |
| `missing` | The field is dropped. If it arrives again later, it's `unexpected`. | consecutive: a record that has the field resets the count |
| `type_mismatch` | The field's type becomes the merge of its old type and the observed one, so earlier records still conform. | total |

Violations are counted per kind and field. The observed type is the merge of every type seen for that kind and field, with the inference rules: `int` and `float` merge into `float`, any other mix into `json`.

### Policies

A policy is a set of conditions:

| Condition | Meaning | `on_missing` | `on_unexpected` | `on_type_mismatch` |
|---|---|---|---|---|
| `field` | A full-match regex on the field name, e.g. `"sensor_.*"` | ✅ | ✅ | ✅ |
| `expected` | The contract's type for the field, as a list of types or groups | ✅ | ❌ | ✅ |
| `observed` | The observed type, as a list of types or groups | ❌ | ✅ | ✅ |

- All the given conditions must match; an omitted one matches everything, so `{}` always matches.
- The order of the policies doesn't matter: one match is enough.
- Types: `int`, `float`, `str`, `bool`, `json`, `null`. Groups: `numeric` (`int`, `float`), `scalar` (`int`, `float`, `str`, `bool`), `any`.
- There is no deny. To leave fields out, use a negative lookahead: `"(?!secret_).*"`.

Rejected when the task is created: a condition under a kind marked ❌, an `evolve` section under any other kind, an invalid regex, an unknown type or group, an unknown key.

`GET /config/options` lists what a policy accepts: `policy_conditions`, `policy_types` and `policy_groups`.

### Protected columns

The columns the checks use, plus `windowby_column` and `groupby_column`, are protected: no policy can drop one. The violation stays an alert. `int` to `float` is allowed.

They are found by attribute name.

### How a change is applied

1. The worker counts the violations. When a count reaches `after_n`, it asks the policies; if none matches, they are asked again at the next violation.
2. The changes accepted for one record become the next contract version, which the worker sends to `serve`. A worker does this once, because it is about to be replaced.
3. `serve` stores the contract and hot-swaps the task onto it. `task_version` grows too, and all counts start over.

Until the swap, records are still checked against the old contract, and alerted.

### Contract versions and restarts

- The contract starts as the declared or inferred schema, at version 1. Every evolution creates the next version.
- With a `SchemaCheck`, `_streamdaq_metadata` includes its version as `contract_version`, in results and alerts.

Under `streamdaq serve`, each task's contract is stored:

| Event | Contract |
|---|---|
| `serve` restarts | the stored one, evolutions included; nothing is inferred again |
| The task is posted again with the same `input` | the stored one, evolutions included |
| The task is posted again with any change in `input` | starts over at version 1, from the new `schema` or a new inference |
| `DELETE /tasks/{id}` | removed |

A session started from Python doesn't store contracts: each run uses the declared schema or infers it.

## Inside the code

### How a source reads data

`BaseSource` has two ways of reading data:

| Method | How | Speed |
|---|---|---|
| `read_typed()` | Pathway parses the messages with a `pw.Schema`, built from the contract. | Very fast. |
| `read_untyped()` | One `data` column with each message as JSON text, which Stream DaQ then extracts and checks as it needs. | Slower: each message goes through Python. |

Which one a task uses:

| Case | Path |
|---|---|
| Monitoring off, native data | `read_typed()` |
| Monitoring on (`SchemaCheck`) | `read_untyped()` |
| Compact data | `read_untyped()` + decoder |
| Schema inference (before the task starts) | `read_untyped()`, in a separate process |

### Where to look

In the order a task goes through them:

| File (under `src/streamdaq/`) | What it holds |
|---|---|
| `schema/base.py` | `SchemaContract` and `SchemaField`: the contract, its Pathway types, and `evolve()` for the next version |
| `io/sources/base.py` | `BaseSource`: reads `schema` and `infer_schema`, and has the two reading paths |
| `io/decoders.py` | The compact data decoders, `evb` included |
| `schema/inference.py` | `sample_records` and `infer_contract` |
| `schema/check.py` | `SchemaCheck` and all its settings, policies included |
| `schema/monitor.py` | `monitor`: splits the messages into valid rows and alerts. The only monitoring code that uses Pathway |
| `schema/validate.py` | `issues`: every violation of one record |
| `schema/throttle.py` | `Throttle`: applies `how_many` and `reset` |
| `schema/evolution.py` | `Evolver`: counts violations, asks the policies and returns the next contract |
| `tasks/base.py` | Starts the worker, runs `monitor` in it, and passes evolved contracts back on a queue |
| `sessions/base.py` | Stores the contracts, and `apply_evolutions` hot-swaps the tasks |
| `api/server.py` | `serve`: calls `apply_evolutions` twice a second |

The end-to-end behavior is in `tests/integration/schema_integration/`.

## Known limitations

- **No flapping detection.** A field that comes and goes is only limited by `after_n`.

## Follow-ups

- **Custom policies:** functions that decide on more than names and types, e.g. "at most 50 fields".
- **Evolution events:** reporting each evolution in an output of its own.
- **Suppression visibility:** exposing the `how_many` counts through the API.
- **Storage:** replacing LMDB, so the worker can store an evolved contract itself and none is lost. After some research SQLite can be beneficial for this.

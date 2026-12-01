# Schema monitoring, sniffing and evolution

## Problem

Today the typed Pathway schema is passed straight to the connector. A record that doesn't match it fails inside Pathway's parser and is dropped with a log line, so Stream DaQ never sees it: there is no alert, no count, and no way to react when a producer changes its payload.

Schema conformance is a data quality matter, so it should be a first-class part of a task, next to `input`, `output` and the checks.

## Goals

1. Detect every schema violation and alert on it, with per-violation settings that keep the number of alerts under control.
2. Support a **declared** schema, a **sniffed** one (inferred from the first records), or a **hybrid** of the two.
3. Let the schema **evolve** for selected violations, under ordered, user-defined policy rules, using the existing task hot-swap.

## One input path

Every source reads each message as **raw JSON text in a `data` column**: `jsonlines` as text lines, `kafka` and `mqtt` with `format="raw"`. Stream DaQ then:

1. builds the **contract**: the declared `schema`, or one sniffed from the first message;
2. parses `data` with it (`split()` in `schema/validation.py`, see Validation): plain JSON for native data, EVB unpacked into one record per reading for compact data;
3. passes the valid rows, as typed columns, to the checks.

Tasks differ only in what happens to the records that don't conform:

| | Without `schema_config` | With `schema_config` |
|---|---|---|
| Contract | the input's `schema` param, or sniffed from the first message | declared, sniffed or hybrid, versioned and stored (see Schema contract) |
| Nonconforming records | **dropped** | **alerts**, never reaching the checks |
| Fields outside the contract | left out | `unexpected` violation |

Why every input goes this way, its pros and cons, the benchmark and the breaking changes are in [one-input-path.md](one-input-path.md).

## Configuration

Schema settings live in their own section, `schema_config`:

```json
"schema_config": {
  "schema": {
    "timestamp": "int",
    "temperature": {"type": "float", "required": true, "nullable": false}
  },
  "sniff": {"first_n": 50, "timeout_seconds": 20},
  "include_raw": false,
  "on_violations": {
    "on_missing": {
      "alert": {"how_many": 10, "reset": "on_evolution"},
      "evolve": {
        "after_n": 100,
        "policies": [{"name": "debug_*", "action": "evolve"}]
      }
    },
    "on_unexpected": {
      "alert": {"how_many": 0},
      "evolve": {
        "after_n": 3,
        "policies": [
          {"name": "sensor_secret_*", "action": "deny"},
          {"name": "sensor_*", "observed": ["numeric"], "action": "evolve"},
          {"custom": "max_50_fields"}
        ]
      }
    },
    "on_type_mismatch": {
      "alert": {"how_many": 0},
      "evolve": {
        "after_n": 5,
        "policies": [{"expected": ["int"], "observed": ["float"], "action": "evolve"}]
      }
    },
    "on_malformed": {"alert": {"how_many": 50, "reset": {"every_seconds": 3600}}},
    "on_null_not_allowed": {"alert": false}
  }
}
```

The same model is used from Python:

```python
from streamdaq.schema.config import SchemaConfig

Task(..., schema_config=SchemaConfig(schema={...}, sniff={"first_n": 50}, on_violations={...}))
```

### Top-level settings

| Setting | Default | Meaning |
|---|---|---|
| `schema` | `{}` | The declared schema. Shorthand (`"int"`) or full form (`{"type", "required", "nullable"}`). Types: `int`, `float`, `str`, `bool`, `json`. Shorthand means required and not nullable. |
| `sniff` | `false` | Infer the schema, or its undeclared part, from the first records. `true` or `{"first_n": 50, "timeout_seconds": 20}`. |
| `include_raw` | `false` | Add the nonconforming record itself to each alert. |
| `on_violations` | `{}` | Per-violation behavior, keyed `on_` and the kind, e.g. `on_missing` (see below). A kind that isn't listed uses the defaults. |

- A task with only `schema_config` and no checks is valid. The API error becomes "At least one instant, window or schema check is required."
- Unknown keys in `schema_config` are rejected, so a misspelt or renamed setting isn't silently ignored.

| `schema` | `sniff` | Contract |
|---|---|---|
| given | off | declared |
| none | on | sniffed |
| given | on | hybrid: declared fields win, sniffing adds the rest |
| none | off | error at task build |

### Per-violation settings

Each entry in `on_violations` has an `alert` section and, for `on_missing`, `on_unexpected` and `on_type_mismatch` only, an optional `evolve` section. An `evolve` section under any other key is rejected when the task is created.

The `on_` keys name the settings; alerts, counters and custom policies keep the plain kind (`"kind": "missing"`).

**`alert`** (default: `{"how_many": 0, "reset": "on_evolution"}`):

| Setting | Default | Meaning |
|---|---|---|
| `how_many` | `0` | How many alerts to produce before going quiet. `0` means every violation is alerted. |
| `reset` | `"on_evolution"` | When the count starts over: `"never"`, `"on_evolution"` (when the contract version changes), or `{"every_seconds": N}` (wall-clock time). |

`"alert": false` disables alerts for that kind.

**`evolve`** (default: absent, so the kind never evolves):

| Setting | Required | Meaning |
|---|---|---|
| `after_n` | yes, `>= 1` | How many violations must be counted before the policies are evaluated. |
| `policies` | yes, non-empty | Ordered list of policy rules. The first matching rule decides. |

## Schema contract

The schema a task validates against is a versioned **contract** (`SchemaContract`). It's built from the config, but it's runtime state, kept apart from the config.

- `version`: starts at 1, incremented by every evolution.
- `fields`: name to `FieldSpec` with `type`, `required`, `nullable` and `origin` (`declared`, `sniffed` or `evolved`).
- **Protected columns** are columns used by checks, plus `windowby_column` and `groupby_column`. They are always required. A protected column that isn't in the contract fails the task at start, with a clear error.
- The Session resolves the contract before the worker starts:
  - if one is stored in LMDB (`schema_contracts`), it is used, which covers restarts and hot-swaps;
  - otherwise a declared, sniffed or hybrid v1 is built and stored.
- The contract travels to the worker in the task payload, so a worker never sniffs.

## Validation

There is a single validation path, the same with and without `schema_config`. The source is read untyped (raw bytes for Kafka and MQTT, raw lines for JSON Lines), and each record goes through one Python function with two steps:

1. **Fast check (every record):** `msgspec` decodes and validates the record against a typed decoder built from the contract. If it succeeds, the record is valid and nothing else runs.
2. **Detailed check (only records the fast check rejected):** msgspec decodes the record untyped (`msgspec.json.decode(data)`), and a name-based validator compares it with the contract and collects **every** issue for the alert. msgspec's typed decoder stops at the first error, so it can't produce the full list itself.

The switch between the two is the exception msgspec raises:

```python
try:
    record = decoder.decode(data)                 # fast check; no exception → valid
except msgspec.DecodeError:
    issues = [{"kind": "malformed"}]              # not JSON: no detailed check needed
except msgspec.ValidationError:
    raw = msgspec.json.decode(data)               # valid JSON that doesn't fit the contract
    issues = [{"kind": "not_an_object"}] if not isinstance(raw, dict) else validate_record(raw, contract)
```

The typed decoder is built inside the worker when it starts (not pickled with the task payload), with `msgspec.defstruct` from the contract:

| Contract | msgspec type |
|---|---|
| `int` | `Annotated[int, msgspec.Meta(ge=-2**63, le=2**63 - 1)]` (Pathway's `int` is 64-bit) |
| `float`, `str`, `bool` | `float`, `str`, `bool` (msgspec accepts an `int` as `float` and never a `bool` as `int`, as the spec requires) |
| `json` | `Any` |
| `nullable` | `T \| None` |
| not `required` | default `msgspec.UNSET`, so a missing field and `null` stay distinguishable |
| whole record | `forbid_unknown_fields=True`, so extra fields are rejected; without `schema_config` it's `False`, so they are left out instead |

The two steps must agree. If the detailed check finds no issue in a record the fast check rejected, the record is treated as valid and a warning is logged once per worker, so a difference in semantics never drops data silently.

| Violation | Meaning | Can evolve |
|---|---|---|
| `missing` | A required field is absent. | ✅ |
| `unexpected` | A field not in the contract. | ✅ |
| `type_mismatch` | Wrong type, with `expected` and `got`. `bool` is never `int`; an `int` is a valid `float`. | ✅ |
| `null_not_allowed` | `null` in a non-nullable field. | ❌ |
| `malformed` | The message isn't valid JSON. | ❌ |
| `not_an_object` | The message is JSON, but not an object. | ❌ |
| `evb_structure` | Compact (EVB) data only: the message structure is invalid. | ❌ |
| `length_mismatch` | Compact (EVB) data only: a values row has the wrong number of values. | ❌ |

- Valid records are projected to typed columns by name: required fields as `T`, optional ones as `T | None`. They then enter the existing check pipeline unchanged.

### UDF output and projection

Every record pays for one Python UDF call, so its output is kept cheap for Pathway to convert:

- The UDF returns a **typed tuple**, not `pw.Json`: one element per contract field in contract order (`T | None`), plus a last element with the issues encoded as a JSON string (`None` for valid records).
- Valid rows (`tup[-1]` is `None`) are projected with native tuple indexing, `pw.unwrap(pw.this.tup[i])` for required fields, so projection runs in Pathway's engine.
- Only bad rows go through a second small UDF that turns the issues string into the alert's `pw.Json`.

Measured on Pathway 0.32.1 (500,000 rows of 6 fields from a file, one machine, totals including reading and startup):

| Pipeline | ns/row |
|---|---|
| read only | ~2,200 |
| no-op Python UDF | ~4,000 |
| msgspec UDF returning a typed tuple | ~5,500 |
| typed tuple + filter + native projection to typed columns | ~8,100 |
| msgspec UDF returning `pw.Json` (no projection yet) | ~12,300 |

The UDF call itself costs about 2 µs per row, several times the msgspec decode (~0.3 µs). Returning `pw.Json` adds about 7 µs more per row, which is why valid rows never go through it.
- **Records with violations are excluded from the checks**, whatever their alert settings.
- Compact (EVB) records are first flattened by name (each message's `fields` zipped with each `values` row, plus the tags). EVB keys are matched regardless of case and surrounding spaces. Compact contracts always have a required `time` field of type `int`. The flattened rows are already Python objects, so the fast check uses `msgspec.convert(row, type=...)` with the same struct; the detailed check is unchanged.
- `NaN`, `Infinity` and non-JSON input raise `msgspec.DecodeError` and are reported as `malformed`.
- An integer outside the 64-bit range in an `int` field fails the fast check, and the detailed check reports a `type_mismatch` with `got: "bigint"`. `bigint` only appears in alerts; it's not a contract type, so it never evolves.

### Supported sources

| Source | One input path and schema monitoring |
|---|---|
| JSON Lines, Kafka, MQTT (native and compact) | ✅ |
| Custom `@source` (native and compact) | ✅ The function returns the raw messages in a `data` column; a compact one also returns a `post_transform`, applied to the valid rows. A typed table is rejected with a clear error. |
| Python connector, compact data | ✅ The EVB messages are turned back into JSON text. |
| Python connector, native data | ❌ The connector class types its rows; used as they are read. |
| Parquet | ❌ Typed columns, not JSON; used as they are read. |
| A plain function as `input=` (Python API) | ❌ Its table is used as it is. Schema monitoring raises a `ValueError` when the task is created. |

## Alerts and outputs

Each violating record produces at most one alert, listing its issues:

```json
{"task": "sensors", "task_version": 2, "contract_version": 3,
 "event_time": 1645334535000,
 "issues": [{"field": "humidity", "kind": "type_mismatch", "expected": "float", "got": "str"}]}
```

- `raw` is added with `include_raw`. The alert shape is otherwise fixed, so downstream consumers (dashboards, other tasks) don't break.
- The field is `event_time` rather than `time`, because Pathway writers add their own `time` column.
- `how_many` is counted **per kind and field** (per kind for `malformed`, `not_an_object`, `evb_structure`). An issue whose count is exhausted is left out of the alert; if every issue of a record is left out, no alert is produced. Nothing in the alert says that alerts were suppressed.
- The counters live in the worker's memory.

| Output | Instant results | Window results | Schema alerts |
|---|---|---|---|
| plain writer (`filename: "q.jsonl"`) | `q.jsonl` | `q_window.jsonl` | `q_schema_alerts.jsonl` |
| `TaskOutput.meta_stream` | ✅ | `_window` suffix | `_schema_alerts` suffix |
| `TaskOutput.valid_only` | rows where every check passed | `_window` suffix | — |
| `TaskOutput.errors_only` | rows where a check failed | `_window` suffix | `_schema_alerts` suffix |

- Window rows are judged only by window checks that have a `must_be`.
- When `schema_config` is present, `_streamdaq_metadata` gains `contract_version`.

## Sniffing

- A short-lived Pathway process reads the source untyped, decodes each message with `msgspec.json.decode`, and collects up to `first_n` **valid** records. Invalid rows (malformed JSON, non-objects, EVB that fails its structure check) are skipped.
- If `timeout_seconds` passes first, the records collected so far are used. With none, the start fails with `TimeoutError`.
- The samples are merged:
  - a field is required only if every sample has it;
  - `int` and `float` merge into `float`;
  - `bool` never merges with `int`; incompatible types merge into `json`;
  - nested values are `json`;
  - a `null` value makes the field nullable; a field that is only ever `null` is a nullable `json`.
- In hybrid mode, a sniffed type that disagrees with a declared field is logged as a warning, and the declared type is kept.
- Without `schema_config`, a source without a `schema` param is sniffed the same way, from the first valid record (`first_n` = 1), waiting the source's `timeout` (default 20 s).
- The sniffed messages are not processed by the task when the source can't replay them (MQTT).

## Evolution

Evolution only runs under `streamdaq serve`. In a Session started from Python, alerts work the same way, `evolve` sections are ignored with one warning at start, and the worker doesn't send violations to the Session.

### What evolution does per kind

| Kind | Change | Counting |
|---|---|---|
| `unexpected` | Add the field as optional, with the observed type (nullable if `null` was seen). | total |
| `missing` | Drop the field from the contract. If it arrives again later, it's `unexpected`. | consecutive: a record that contains the field resets the count |
| `type_mismatch` | Change the field's type to the observed type. | total |

The observed type is the merge of all types seen for that kind and field, using the sniffing merge rules.

**Guards** run before the policies and can't be overridden:
- protected columns are never dropped;
- the only type change allowed on a protected column is `int` to `float`.

A violation stopped by a guard stays an alert.

### Policy rules

```python
class PolicyRule(BaseModel):
    # Conditions: all given conditions must match (AND). An omitted condition matches everything.
    name: str | list[str] | None = None          # glob(s), e.g. "sensor_*"; a list means any of them
    name_regex: str | None = None                # full-match regex; not together with `name`
    expected: list[TypeOrGroup] | None = None    # the contract's type for the field
    observed: list[TypeOrGroup] | None = None    # the type that actually arrived

    # Decision: exactly one of the two.
    action: Literal["evolve", "deny"] | None = None
    custom: str | None = None                    # name of a @schema_policy function

    label: str | None = None                     # optional, for logs
```

- Types: `int`, `float`, `str`, `bool`, `json`, `null`. Groups: `numeric` (`int`, `float`), `scalar` (`int`, `float`, `str`, `bool`), `any`.
- A `custom` rule may also have conditions; the function is then only called when they match.

Conditions that don't apply to a kind are rejected when the task is created:

| Condition | `missing` | `unexpected` | `type_mismatch` |
|---|---|---|---|
| `name`, `name_regex` | ✅ | ✅ | ✅ |
| `expected` | ✅ | ❌ | ✅ |
| `observed` | ❌ | ✅ | ✅ |

Also rejected at creation: a rule with both or neither of `action` and `custom`; `name` together with `name_regex`; an invalid regex; an unknown type or group. Unknown `custom` names are rejected under `streamdaq serve`, where custom policies are loaded.

### When decisions are made

1. **Worker, per record.** A violation of an evolvable kind is sent to the Session over a `multiprocessing.Queue` (a forked worker can't open the Session's LMDB), with kind, field, observed type, event time and contract version. For `missing`, the worker also sends one reset when a field with an open streak arrives again. Messages are batched.
2. **Session.** Counters per kind and field are kept in LMDB (`schema_violations`), scoped to the current contract version. Messages for older versions are ignored.
3. **Watcher, every 5 s.** For each counter that has reached its kind's `after_n`, the guards run, then the rules are evaluated from top to bottom. The first rule whose conditions match decides:
   - `action: "evolve"`: the change is accepted;
   - `action: "deny"`: final for that kind and field until the contract changes;
   - `custom`: `True` accepts, `False` keeps it pending and asks again at a later pass **only if the counter has grown**, `None` continues with the next rule.

   If no rule matches, the violation is only alerted.
4. **Apply.** All changes accepted in one pass are merged into contract v+1, which is stored in LMDB, and the task is hot-swapped once. Counters of the old version are discarded.

Records arriving between reaching `after_n` and the new worker starting are still validated against the old contract and still alerted (within `how_many`).

### Custom policies

```python
from streamdaq.custom import schema_policy

@schema_policy("max_50_fields")
def max_50_fields(violation: Violation, contract: ContractView) -> bool | None:
    return len(contract.fields) < 50
```

They're loaded with `streamdaq serve --files`. Return `True` to evolve, `False` to keep it pending, `None` for no opinion.

```python
@dataclass(frozen=True)
class Violation:
    kind: Literal["missing", "unexpected", "type_mismatch"]
    field: str
    expected_type: FieldType | None     # None for "unexpected"
    observed_type: FieldType | None     # None for "missing"
    count: int                          # consecutive for "missing", total otherwise
    first_seen: int                     # event time, ms
    last_seen: int                      # event time, ms

@dataclass(frozen=True)
class ContractView:                     # read-only snapshot
    version: int
    fields: Mapping[str, FieldSpec]
```

A policy only answers "evolve or not". It can't change the contract; changes go only through step 4.

### API

- `GET /config/options` lists `schema_policies` (built-in rule fields, types, groups, and registered custom policies).
- `DELETE /tasks/{id}` also removes the task's contract and violation counters.

## Known limitations

- `how_many` counters live in the worker's memory, so they restart from zero when the worker restarts or is hot-swapped. As a result `reset: "never"` behaves like `"on_evolution"`.
- A field that comes and goes is only limited by the `after_n` thresholds; there is no flapping detection.
- Dropping a column changes the shape of the meta-stream, which can break sinks with a fixed table schema.

## Out of scope / follow-ups

- **Plain functions as `input=`:** run them on the one input path too, so the Python API can use schema monitoring without a source class.
- **Evolution events:** reporting each evolution in an output whose shape doesn't break alert consumers.
- **Suppression visibility:** exposing `how_many` counters through the API.
- **Persistent `how_many` counters** across restarts.

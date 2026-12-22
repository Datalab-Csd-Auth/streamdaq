# Implicit checks

A check normally names one column: `Mean("temperature")`, `InRange("r", "temperature", 0, 100)`. An **implicit check** names a column *type* instead, and Stream DaQ applies it to every column of that type. It builds on schema monitoring: the column types are known from the declared, sniffed or evolved contract, and from the typed table every input produces.

## Usage

Put a marker where the column name goes:

| Marker | Matches columns of type |
|---|---|
| `"@numeric"` | `int`, `float` |
| `"@categorical"` | `str` |

```python
task.add_window_checks(
    WindowDataQualityCheck("mean", Mean("@numeric"), ">= 0"),
    WindowDataQualityCheck("missing", MissingCount("@numeric"), "== 0"),
    WindowDataQualityCheck("mean_length", MeanLength("@categorical")),
    window=pw.temporal.tumbling(duration=10_000),
)
task.add_instant_checks(InRange("in_range", "@numeric", 0, 100))
```

Through the REST API, the payload keeps its shape:

```json
{"name": "mean", "measure": {"type": "Mean", "params": {"column": "@numeric"}}, "must_be": ">= 0"}
{"name": "in_range", "check_class": "InRange", "params": {"column": "@numeric", "low": 0, "high": 100}}
```

## Behavior

- **One result per column.** A check becomes one check per matching column, named `{check}_{column}`. With numeric `temperature` and `humidity`, `"mean"` gives `mean_temperature` and `mean_humidity` in the window output, and each has its own `must_be` verdict.
- **Scope.** Window checks whose measure takes a single `column`, and instant checks with a single `column`. Multi-column ones (`Correlation`, row comparisons) still name their columns.
- **The check must apply to the type.** A column matches when its type fits the marker and the measure or check's own applicability allows it. `MeanLength("@categorical")` is valid. `Mean("@categorical")` matches nothing.
- **Skipped columns.** The `windowby_column` and the `groupby_column`(s) are never matched. A time column or a group key isn't a feature.
- **No match is an error.** A marker that matches no column stops the task at start: `Check 'mean' matches no numeric columns`. This catches typos and checks that can't apply.
- **Explicit and implicit checks mix.** A task can have both. An expanded name must not clash with another check's name.
- **Schema evolution.** When evolution adds a field, the task is hot-swapped and its checks are expanded again, so a new numeric field gets every `@numeric` check without any change to the task.
- **Valid / errors split.** `TaskOutput`'s `valid_only` and `errors_only` judge a row by every expanded check, the same as by explicit ones.

## Implementation

- **Where the types come from.** The typed table the worker reads (`table.schema.typehints()`, with `X | None` unwrapped). This works the same with or without `schema_config` and for every source, so no contract has to be passed around.
- **When the expansion runs.** In `Task._pw_task_worker_function` (`src/streamdaq/tasks/base.py`), after the input is read and before the instant and window graphs are built:
  ```python
  self.instant_checks, self.window_checks = expand_implicit_checks(
      self.instant_checks, self.window_checks, column_types, excluded=...
  )
  ```
  It runs in the worker on its own copy of the task. Everything after it, including the output split, sees only explicit checks.
- **New module `src/streamdaq/checks/implicit.py`.**
  - `IMPLICIT_COLUMNS = {"@numeric": DataTypeApplicability.NUMERIC_ONLY, "@categorical": DataTypeApplicability.CATEGORICAL_ONLY}`, reusing the enum and `is_applicable_to` in `utils/data_type_applicability.py`.
  - `expand_implicit_checks()` copies each marked check with `dataclasses.replace`: a new `name`, and a new `column` on the check or on its `measure`.
- **`Task.referenced_columns()`** leaves the markers out. It feeds `contract.require()` and the fields that evolution protects (`sessions/base.py`), and must not require a field called `@numeric`.
- **No other changes.** `column` stays a `str`, so the check and measure classes and the API models are unchanged.

## Limitations

- `bool` and `json` columns are neither numeric nor categorical, so no marker matches them.
- In compact data, a tag column (e.g. `plant`) is `str`, so `@categorical` matches it unless it is a `groupby_column`.

## Follow-ups

- More markers, if needed (e.g. `@any`, `@bool`).
- Per-column `must_be` thresholds for one implicit check.

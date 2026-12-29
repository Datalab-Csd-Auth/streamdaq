import dataclasses
import multiprocessing
import operator
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import reduce
from multiprocessing.queues import Queue
from pathlib import Path
from typing import Any, Self

import dill
import pathway as pw

from streamdaq.checks.base import DataQualityCheck
from streamdaq.checks.implicit import expand_implicit_checks
from streamdaq.checks.instant.base import InstantDataQualityCheck
from streamdaq.checks.window.base import WindowDataQualityCheck
from streamdaq.io.sources import BaseSource
from streamdaq.measures.base import DataQualityMeasure
from streamdaq.orchestration.utils import gracefully_kill, load_additional_files
from streamdaq.schema.check import SchemaCheck
from streamdaq.schema.inference import infer_contract, sample_records
from streamdaq.schema.monitor import monitor
from streamdaq.storage.watermark_store import WatermarkStore
from streamdaq.tasks.task_output import TaskOutput
from streamdaq.temporal.windows.commons import WINDOW_END_COLUMN_NAME, WINDOW_START_COLUMN_NAME
from streamdaq.windows.base import Window


def _run_task_in_worker(
    files_path: str | None,
    task_payload: bytes,
    evolutions: Queue | None = None,
) -> None:
    # Reload user files before deserializing the task for MacOS multiprocessing compatibility
    if files_path:
        load_additional_files(files_path)

    task = dill.loads(task_payload)
    if isinstance(task.input, BaseSource):
        task.input.files_path = files_path
    task._evolutions = evolutions
    task._pw_task_worker_function()


@dataclass
class Task:
    input: Callable[[Any], pw.Table]
    output: Callable[[Any], None] | TaskOutput
    name: str | None = None
    instant_checks: list[InstantDataQualityCheck] = field(default_factory=lambda: [])
    window_checks: list[WindowDataQualityCheck] = field(default_factory=lambda: [])
    schema_check: SchemaCheck | None = None
    window: Window | None = None
    windowby_column: str | None = None
    groupby_column: str | None = None
    wait_for_late: int | None = None
    include_window_bounds: bool = True
    include_streamdaq_metadata: bool = True
    append_only_input: bool = True
    input_kwargs: dict[str, Any] = field(default_factory=lambda: {})
    output_kwargs: dict[str, Any] = field(default_factory=lambda: {})
    inactivity_detection_params: dict[str, Any] | None = None
    files_path: str | None = None
    watermark_path: str | None = None
    version: int = 1

    def __post_init__(self):
        self.instant_table: pw.Table | None = None
        self.window_table: pw.Table | None = None
        self._pw_process: multiprocessing.Process | None = None
        self._evolutions: Queue | None = None
        self._resume_instant_watermark: int | None = None
        self._resume_window_watermark: int | None = None
        if self.schema_check is not None:
            self.__validate_schema_check()

    def add_instant_checks(self, *instant_checks: InstantDataQualityCheck) -> Self:
        for instant_check in instant_checks:
            self.instant_checks.append(instant_check)
        return self

    def add_window_checks(self, *window_checks: WindowDataQualityCheck, window: Window) -> Self:
        self.window = window
        for window_check in window_checks:
            self.window_checks.append(window_check)
        return self

    def add_checks(
        self, *checks: DataQualityCheck | SchemaCheck, window: Window | None = None
    ) -> Self:
        schema_checks = [check for check in checks if isinstance(check, SchemaCheck)]
        if len(schema_checks) > 1 or (schema_checks and self.schema_check is not None):
            raise ValueError("A task can have at most one SchemaCheck.")
        if schema_checks:
            self.schema_check = schema_checks[0]
            self.__validate_schema_check()

        instant_checks = [check for check in checks if isinstance(check, InstantDataQualityCheck)]
        window_checks = [check for check in checks if isinstance(check, WindowDataQualityCheck)]
        if len(window_checks) > 0 and window is None:
            raise ValueError("TODO CANNOT INSTANTIATE WINDOW CHECKS WITHOUT WINDOW")

        if len(window_checks) == 0 and window is not None:
            raise ValueError(
                "TODO WINDOW IS PROVIDED BUT NO WINDOW CHECKS",
                "WINDOW WILL BE IGNORED BUT PROBABLY THIS IS NOT WHAT YOU WANT",
            )

        self.add_instant_checks(*instant_checks)
        if window_checks:
            self.add_window_checks(*window_checks, window=window)

        return self

    def __validate_schema_check(self) -> None:
        # Checked here, so a task that can't be monitored fails when it's created, not in the worker
        if (
            not isinstance(self.input, BaseSource)
            or type(self.input).read_untyped is BaseSource.read_untyped
        ):
            raise ValueError("A SchemaCheck needs an input source that reads raw messages.")

    def gracefully_kill(self, timeout_seconds: int) -> None:
        if self._pw_process is None:
            return
        gracefully_kill(self._pw_process, timeout_seconds)

    def _start_pw_process(self) -> None:
        # Schema inference, before the worker starts, so the worker gets the contract with the task
        if isinstance(self.input, BaseSource) and self.input.contract is None:
            if self.input.infer_schema:
                records = sample_records(
                    self.input, **self.input.infer_schema, files_path=self.files_path
                )
                self.input.contract = infer_contract(records)
        self._evolutions = None
        task_payload = dill.dumps(self)
        # The worker puts an evolved contract here; a queue can't go through dill, so it's an arg.
        # Only `streamdaq serve` reads it, so a Python session never evolves
        if self.schema_check is not None and self.schema_check.evolves():
            self._evolutions = multiprocessing.Queue()
        self._pw_process = multiprocessing.Process(
            target=_run_task_in_worker, args=(self.files_path, task_payload, self._evolutions)
        )
        self._pw_process.start()

    def _pw_task_worker_function(self):
        watermark_store = WatermarkStore(self.watermark_path) if self.watermark_path else None
        if watermark_store is not None:
            self._resume_instant_watermark = watermark_store.read_instant_watermark()
            self._resume_window_watermark = watermark_store.read_window_watermark()

        schema_alerts_table = None
        if self.schema_check is not None:
            # Monitor schema
            on_evolve = self._evolutions.put if self._evolutions is not None else None
            # The task itself holds the window and group columns
            column_users = [self, *self.instant_checks, *(c.measure for c in self.window_checks)]
            table, schema_alerts_table = monitor(
                self.input, self.schema_check, on_evolve, column_users
            )
            schema_alerts_table = self.__add_streamdaq_metadata(schema_alerts_table)
        else:
            table = self.input(**self.input_kwargs)
        if self.append_only_input:
            # Without it, Pathway keeps state for retractions that never come, so memory grows
            table = table.assert_append_only()
        inactivity_table = self.__set_up_inactivity_detection(table)

        self.__expand_implicit_checks(table)
        instant_table, window_table = self.__construct_pw_dag(table)
        if watermark_store is not None:
            self.__subscribe_watermark(instant_table, window_table, watermark_store)

        if isinstance(self.output, TaskOutput):
            self.__write_task_output(
                instant_table, window_table, inactivity_table, schema_alerts_table
            )
        elif isinstance(self.output, Callable):
            if instant_table:
                self.output(instant_table, **self.output_kwargs)
            if inactivity_table:
                self.output(inactivity_table, **self._output_kwargs_with_suffix("inactivity"))
            if window_table:
                self.output(window_table, **self._output_kwargs_with_suffix("window"))
            if schema_alerts_table is not None:
                self.output(schema_alerts_table, **self._output_kwargs_with_suffix("schema_alerts"))

        try:
            pw.run(monitoring_level=pw.MonitoringLevel.NONE, default_logging=False)
        finally:
            if watermark_store is not None:
                watermark_store.close()

    def __write_task_output(
        self,
        instant_table: pw.Table | None,
        window_table: pw.Table | None,
        inactivity_table: pw.Table | None,
        schema_alerts_table: pw.Table | None,
    ) -> None:
        """Writes every result to `meta_stream`, and splits them by the checks' verdicts.

        `valid_only` gets the rows where every check passed, `errors_only` the rows where any
        check failed. Window rows are judged by the window checks that have a `must_be`, and go
        to a `_window` destination; inactivity rows only go to `meta_stream`, at `_inactivity`.
        Schema alerts are all errors, so they go to `meta_stream` and `errors_only`, at
        `_schema_alerts`.
        """
        output = self.output
        instant_checks = [check.name for check in self.instant_checks]
        window_checks = [check.name for check in self.window_checks if check.must_be is not None]
        tables = [
            (instant_table, instant_checks, None),
            (window_table, window_checks, "window"),
            (inactivity_table, [], "inactivity"),
            (schema_alerts_table, [], "schema_alerts"),
        ]
        for table, check_names, suffix in tables:
            if table is None:
                continue
            output.meta_stream(
                table, **self._output_kwargs_with_suffix(suffix, output.meta_stream_kwargs)
            )
            if not check_names:
                continue
            # A null verdict (e.g. a check on a missing optional field) counts as a failure
            passed = reduce(
                operator.and_, [pw.coalesce(pw.this[name], False) for name in check_names]
            )
            if output.valid_only is not None:
                output.valid_only(
                    table.filter(passed),
                    **self._output_kwargs_with_suffix(suffix, output.valid_only_kwargs),
                )
            if output.errors_only is not None:
                output.errors_only(
                    table.filter(~passed),
                    **self._output_kwargs_with_suffix(suffix, output.errors_only_kwargs),
                )
        # TaskOutput has meta_Stream, valid_only, and errors_only kwargs for each stream
        # So we wire schema_alerts_table to errors_only
        if schema_alerts_table is not None and output.errors_only is not None:
            output.errors_only(
                schema_alerts_table,
                **self._output_kwargs_with_suffix("schema_alerts", output.errors_only_kwargs),
            )

    def _output_kwargs_with_suffix(
        self, suffix: str | None, output_kwargs: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Derive output kwargs for a secondary table (window / inactivity) by suffixing the
        destination of the primary (instant) output, so each table lands in its own sink.

        ``output_kwargs`` defaults to the task's; ``TaskOutput`` passes each stream's own.
        Without a suffix, the destination is kept as it is.
        """
        output_kwargs = self.output_kwargs if output_kwargs is None else output_kwargs
        if suffix is None:
            return dict(output_kwargs)
        destination_keys = ("filename", "topic_name", "topic", "table_name")
        for key in destination_keys:
            if key not in output_kwargs:
                continue
            if key == "filename":
                path = Path(output_kwargs["filename"])
                value = str(path.parent / f"{path.stem}_{suffix}{path.suffix}")
            else:
                value = f"{output_kwargs[key]}_{suffix}"
            return {**output_kwargs, key: value}
        return dict(output_kwargs)

    def __set_up_inactivity_detection(self, input_table: pw.Table) -> pw.Table | None:
        if not self.inactivity_detection_params:
            return None

        # https://pathway.com/developers/api-docs/temporal#pathway.stdlib.temporal.inactivity_detection
        kwargs = {
            "allowed_inactivity_period": pw.Duration(
                seconds=self.inactivity_detection_params["allowed_inactivity_period_sec"]
            ),
            "refresh_rate": pw.Duration(
                seconds=self.inactivity_detection_params["refresh_rate_sec"]
            ),
            "instance": (
                pw.this[self.inactivity_detection_params["groupby_column"]]
                if self.inactivity_detection_params["groupby_column"]
                else None
            ),
        }
        return input_table.assert_append_only().inactivity_detection(**kwargs)

    def __subscribe_watermark(
        self,
        instant_table: pw.Table | None,
        window_table: pw.Table | None,
        watermark_store: WatermarkStore,
    ) -> None:
        if instant_table is not None and self.windowby_column:
            self.__subscribe_instant_watermark(instant_table, watermark_store)

        if window_table is not None and self.include_window_bounds:
            self.__subscribe_window_watermark(window_table, watermark_store)

    def __subscribe_instant_watermark(
        self,
        instant_table: pw.Table,
        watermark_store: WatermarkStore,
    ) -> None:
        windowby_column = self.windowby_column

        def on_instant(key, row, time, is_addition):
            if is_addition:
                watermark_store.advance_instant_to(int(row[windowby_column]))

        pw.io.subscribe(instant_table, on_instant)

    def __subscribe_window_watermark(
        self,
        window_table: pw.Table,
        watermark_store: WatermarkStore,
    ) -> None:
        def on_window(key, row, time, is_addition):
            if is_addition:
                watermark_store.advance_window_to(int(row[WINDOW_END_COLUMN_NAME]))

        pw.io.subscribe(window_table, on_window)

    def __expand_implicit_checks(self, table: pw.Table) -> None:
        # Only in the worker, where the column types are known, whatever the source
        column_types = table.schema.typehints()
        # A time or a group column isn't a feature to check
        excluded = {self.windowby_column, self.groupby_column}
        self.instant_checks = expand_implicit_checks(self.instant_checks, column_types, excluded)
        self.window_checks = expand_implicit_checks(self.window_checks, column_types, excluded)

    def __construct_pw_dag(self, table: pw.Table) -> pw.Table:
        self.instant_table = self.__construct_instant_pw_dag(table) if self.instant_checks else None
        self.window_table = self.__construct_window_pw_dag(table) if self.window_checks else None
        return self.instant_table, self.window_table

    def __construct_instant_pw_dag(self, table: pw.Table) -> pw.Table:
        # Set the instant checks watermark (if any)
        if self._resume_instant_watermark is not None and self.windowby_column:
            table = table.filter(table[self.windowby_column] >= self._resume_instant_watermark)

        # Construct instant checks
        kwargs: dict[str, pw.ColumnExpression] = dict()
        for instant_check in self.instant_checks:
            kwargs[instant_check.name] = instant_check.get_measurement_expression()
        assessment_table = table.with_columns(**kwargs)

        # Append streamdaq metadata as JSON (if user has opted in)
        return self.__add_streamdaq_metadata(assessment_table)

    def __add_streamdaq_metadata(self, table: pw.Table) -> pw.Table:
        if self.include_streamdaq_metadata:
            metadata = {"task_name": self.name, "task_version": self.version}
            # Alerts and results then say which schema version they were checked against
            if self.schema_check is not None:
                metadata["contract_version"] = self.input.contract.version
            return table.with_columns(_streamdaq_metadata=pw.Json(metadata))
        return table

    def __collect_reduce_measurement_assessment_kwargs(
        self,
    ) -> tuple[dict[str, pw.ColumnExpression]]:
        reduce_kwargs: dict[str, pw.ColumnExpression] = dict()
        measurement_kwargs: dict[str, pw.ColumnExpression] = dict()
        assessment_kwargs: dict[str, pw.ColumnExpression] = dict()

        reduce_kwargs = (
            {}
            if not self.include_window_bounds
            else {
                WINDOW_START_COLUMN_NAME: pw.this._pw_window_start,
                WINDOW_END_COLUMN_NAME: pw.this._pw_window_end,
            }
        )

        # The group each window belongs to, so that grouped results can be told apart
        if self.groupby_column:
            reduce_kwargs[self.groupby_column] = pw.this._pw_instance

        for window_check in self.window_checks:
            # collect reduce kwargs
            reduce_kwargs.update(window_check.get_reduce_kwargs())

            # collect measurement kwargs
            measurement_expression = window_check.get_measurement_expression()
            if measurement_expression is not None:
                measurement_kwargs[window_check.name] = measurement_expression

            # collect assessment kwargs
            assessment_expression = window_check.get_assessment_expression()
            if assessment_expression is not None:
                assessment_kwargs[window_check.name] = assessment_expression

        return reduce_kwargs, measurement_kwargs, assessment_kwargs

    def __cleanup_window_pw_dag_columns(
        self,
        table: pw.Table,
        reduce_kwargs: dict[str, pw.ColumnExpression],
        measurement_kwargs: dict[str, pw.ColumnExpression],
        assessment_kwargs: dict[str, pw.ColumnExpression],
    ) -> pw.Table:
        all_columns = set(reduce_kwargs.keys())
        all_columns.update(set(measurement_kwargs.keys()))
        all_columns.update(set(assessment_kwargs.keys()))
        columns_to_remove = [
            column
            for column in all_columns
            if column.startswith(DataQualityMeasure._streamdaq_internal_prefix)
        ]
        return table.without(*columns_to_remove)

    def __construct_window_pw_dag(self, table: pw.Table) -> pw.Table:
        # Collect all kwargs for reduce, measurement, and assessment
        reduce_kwargs, measurement_kwargs, assessment_kwargs = (
            self.__collect_reduce_measurement_assessment_kwargs()
        )

        # Collect the window checks watermark (if any)
        watermark_aware_window = (
            self.window
            if self._resume_window_watermark is None
            else dataclasses.replace(self.window, origin=self._resume_window_watermark)
        )

        # Construct the pathway DAG
        reduced = table.windowby(
            table[self.windowby_column],
            window=watermark_aware_window,
            behavior=pw.temporal.exactly_once_behavior(shift=self.wait_for_late),
            instance=table[self.groupby_column] if self.groupby_column else None,
        ).reduce(**reduce_kwargs)
        measurements_table = reduced.with_columns(**measurement_kwargs)
        assessments_table = measurements_table.with_columns(**assessment_kwargs)

        # Cleanup streamdaq-internal, intermediate columns
        assessments_table = self.__cleanup_window_pw_dag_columns(
            assessments_table,
            reduce_kwargs,
            measurement_kwargs,
            assessment_kwargs,
        )

        return self.__add_streamdaq_metadata(assessments_table)

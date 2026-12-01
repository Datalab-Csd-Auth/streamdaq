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
from streamdaq.checks.instant.base import InstantDataQualityCheck
from streamdaq.checks.window.base import WindowDataQualityCheck
from streamdaq.io.sources import BaseSource
from streamdaq.measures.base import DataQualityMeasure
from streamdaq.orchestration.utils import gracefully_kill, load_additional_files
from streamdaq.schema.config import SchemaConfig
from streamdaq.schema.contract import SchemaContract
from streamdaq.schema.validation import ViolationReporter, build_alerts
from streamdaq.storage.watermark_store import WatermarkStore
from streamdaq.tasks.task_output import TaskOutput
from streamdaq.temporal.windows.commons import WINDOW_END_COLUMN_NAME, WINDOW_START_COLUMN_NAME
from streamdaq.windows.base import Window


def _run_task_in_worker(
    files_path: str | None,
    task_payload: bytes,
    violations_queue: Queue | None = None,
) -> None:
    # Reload user files before deserializing the task for MacOS multiprocessing compatibility
    if files_path:
        load_additional_files(files_path)

    task = dill.loads(task_payload)
    if isinstance(task.input, BaseSource):
        task.input.files_path = files_path
    task._violations_queue = violations_queue
    task._pw_task_worker_function()


@dataclass
class Task:
    input: Callable[[Any], pw.Table]
    output: Callable[[Any], None] | TaskOutput
    name: str | None = None
    instant_checks: list[InstantDataQualityCheck] = field(default_factory=lambda: [])
    window_checks: list[WindowDataQualityCheck] = field(default_factory=lambda: [])
    window: Window | None = None
    windowby_column: str | None = None
    groupby_column: str | list[str] | None = None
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
    schema_config: SchemaConfig | None = None
    contract: SchemaContract | None = None  # resolved by the session before the task starts

    def __post_init__(self):
        self.instant_table: pw.Table | None = None
        self.window_table: pw.Table | None = None
        self._pw_process: multiprocessing.Process | None = None
        self._violations_queue: Queue | None = None
        self._schema_evolution = False  # set by the session, which runs the evolution
        self._resume_instant_watermark: int | None = None
        self._resume_window_watermark: int | None = None
        if self.schema_config is not None:
            self.__set_up_schema_monitoring()

    def __set_up_schema_monitoring(self) -> None:
        if not isinstance(self.input, BaseSource):
            source_type = getattr(self.input, "source_type", "") or type(self.input).__name__
            raise ValueError(f"Schema monitoring is not supported for '{source_type}' sources.")
        if self.schema_config.schema_:
            # It replaces the input's `schema` param, kept for older payloads
            self.input.schema_params = self.schema_config.schema_
        if not self.input.schema_params and not self.schema_config.sniff:
            raise ValueError("Schema checks need a 'schema', 'sniff' enabled, or both.")

    def add_instant_checks(self, *instant_checks: InstantDataQualityCheck) -> Self:
        for instant_check in instant_checks:
            self.instant_checks.append(instant_check)
        return self

    def add_window_checks(self, *window_checks: WindowDataQualityCheck, window: Window) -> Self:
        self.window = window
        for window_check in window_checks:
            self.window_checks.append(window_check)
        return self

    def add_checks(self, *checks: DataQualityCheck, window: Window | None = None) -> Self:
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

    def gracefully_kill(self, timeout_seconds: int) -> None:
        if self._pw_process is None:
            return
        gracefully_kill(self._pw_process, timeout_seconds)

    def build_contract(self) -> tuple[SchemaContract, list[str]]:
        """The declared, sniffed or hybrid contract, and any declared/sniffed type conflicts."""
        contract = SchemaContract.from_schema_params(self.input.schema_params)
        conflicts = []
        if self.schema_config.sniff:
            sniffed = self.input.sniff(self.schema_config.sniff)
            if contract.fields:
                contract, conflicts = contract.merge(sniffed)
            else:
                contract = sniffed
        return self.input.with_time(contract), conflicts

    def referenced_columns(self) -> set[str]:
        """The columns the checks, the windowing and the grouping use."""
        columns = {self.windowby_column, *self._group_columns()}
        users = [*self.instant_checks, *(check.measure for check in self.window_checks)]
        for user in users:
            columns.update(getattr(user, "columns", None) or [])
            for attribute in ("column", "time_column", "other_column"):
                columns.add(getattr(user, attribute, None))
        columns.discard(None)
        return columns

    def _start_pw_process(self) -> None:
        # A queue can't be serialized with the task; the worker gets it as a process argument
        self._violations_queue = None
        task_payload = dill.dumps(self)
        # The worker sends the violations that can evolve back to the session, which counts them
        if self._schema_evolution:
            self._violations_queue = multiprocessing.Queue()
        self._pw_process = multiprocessing.Process(
            target=_run_task_in_worker,
            args=(self.files_path, task_payload, self._violations_queue),
        )
        self._pw_process.start()

    def _pw_task_worker_function(self):
        watermark_store = WatermarkStore(self.watermark_path) if self.watermark_path else None
        if watermark_store is not None:
            self._resume_instant_watermark = watermark_store.read_instant_watermark()
            self._resume_window_watermark = watermark_store.read_window_watermark()

        if self.schema_config is not None:
            table, alerts_table = self.__read_monitored()
        else:
            table, alerts_table = self.input(**self.input_kwargs), None
        if self.append_only_input:
            # Without it, Pathway keeps state for retractions that never come, so memory grows
            table = table.assert_append_only()
        inactivity_table = self.__set_up_inactivity_detection(table)

        instant_table, window_table = self.__construct_pw_dag(table)
        if watermark_store is not None:
            self.__subscribe_watermark(instant_table, window_table, watermark_store)

        if isinstance(self.output, TaskOutput):
            self.__write_task_output(instant_table, window_table, inactivity_table, alerts_table)
        elif isinstance(self.output, Callable):
            if instant_table:
                self.output(instant_table, **self.output_kwargs)
            if inactivity_table:
                self.output(inactivity_table, **self._output_kwargs_with_suffix("inactivity"))
            if window_table:
                self.output(window_table, **self._output_kwargs_with_suffix("window"))
            if alerts_table is not None:
                self.output(alerts_table, **self._output_kwargs_with_suffix("schema_alerts"))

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
        alerts_table: pw.Table | None,
    ) -> None:
        """Writes every result to `meta_stream`, and splits them by the checks' verdicts.

        `valid_only` gets the rows where every check passed, `errors_only` the rows where any
        check failed. Window rows are judged by the window checks that have a `must_be`, and go
        to a `_window` destination; inactivity rows only go to `meta_stream`, at `_inactivity`.
        Schema alerts go to a `_schema_alerts` destination, for both `meta_stream` and
        `errors_only`.
        """
        output = self.output
        instant_checks = [check.name for check in self.instant_checks]
        window_checks = [check.name for check in self.window_checks if check.must_be is not None]
        tables = [
            (instant_table, instant_checks, None),
            (window_table, window_checks, "window"),
            (inactivity_table, [], "inactivity"),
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
        if alerts_table is not None:
            output.meta_stream(
                alerts_table,
                **self._output_kwargs_with_suffix("schema_alerts", output.meta_stream_kwargs),
            )
            if output.errors_only is not None:
                output.errors_only(
                    alerts_table,
                    **self._output_kwargs_with_suffix("schema_alerts", output.errors_only_kwargs),
                )

    def _output_kwargs_with_suffix(
        self, suffix: str | None, output_kwargs: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Derive output kwargs for a secondary table (window / inactivity / alerts) by suffixing
        the destination of the primary (instant) output, so each table lands in its own sink.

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

    def __read_monitored(self) -> tuple[pw.Table, pw.Table]:
        """Reads the raw input and validates it against the contract.

        Returns the valid rows as typed columns and the schema alerts. Records with violations
        only become alerts; they never reach the checks.
        """
        source, contract = self.input, self.contract
        reporter = None
        if self._violations_queue is not None:
            reporter = ViolationReporter(
                set(self.schema_config.evolution), contract.version, self.windowby_column
            )
        valid, alert_bodies, checked = source.parse(
            source.read_raw(),
            contract,
            self.schema_config,
            time_column=self.windowby_column,
            reporter=reporter,
        )
        if reporter is not None:
            queue = self._violations_queue
            pw.io.subscribe(
                checked,
                on_change=lambda key, row, time, is_addition: None,
                on_time_end=lambda time: reporter.flush(queue),
            )
        alerts = build_alerts(
            alert_bodies,
            task_name=self.name,
            task_version=self.version,
            contract_version=contract.version,
            include_raw=self.schema_config.include_raw,
        )
        return valid, alerts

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
            if self.contract is not None:
                metadata["contract_version"] = self.contract.version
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
        group_columns = self._group_columns()
        if len(group_columns) == 1:
            reduce_kwargs[group_columns[0]] = pw.this._pw_instance
        else:
            for index, column in enumerate(group_columns):
                reduce_kwargs[column] = pw.this._pw_instance[index]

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

    def _group_columns(self) -> list[str]:
        if self.groupby_column is None:
            return []
        if isinstance(self.groupby_column, str):
            return [self.groupby_column]
        return list(self.groupby_column)

    def __window_instance(self, table: pw.Table) -> pw.ColumnExpression | None:
        group_columns = self._group_columns()
        if not group_columns:
            return None
        if len(group_columns) == 1:
            return table[group_columns[0]]
        # Several columns group together as one tuple key
        return pw.make_tuple(*(table[column] for column in group_columns))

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
            instance=self.__window_instance(table),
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

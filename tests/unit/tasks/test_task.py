import json
import multiprocessing
import queue
from unittest.mock import MagicMock, patch

import dill
import pandas as pd
import pathway as pw
import pytest
from pathway.internals.parse_graph import G

from streamdaq.api.engine import build_task
from streamdaq.api.models import TaskConfig
from streamdaq.checks import InRange
from streamdaq.checks.window.base import WindowDataQualityCheck
from streamdaq.io.sources import JsonlinesSource, ParquetSource
from streamdaq.measures import Mean, MissingCount
from streamdaq.measures.registry import MEASURE_REGISTRY
from streamdaq.orchestration.utils import load_additional_files
from streamdaq.schema import SchemaCheck
from streamdaq.schema.evolution import Evolver
from streamdaq.tasks.base import Task, _run_task_in_worker
from streamdaq.tasks.task_output import TaskOutput

_INT_FIELD = {"type": "int", "required": True, "nullable": False}
_MEASURE_NAME = "_SpawnSum"
_CHECK_NAME = "wc_spawn_sum"
_WORKER_JOIN_TIMEOUT_SECONDS = 30

_MEASURE_FILE = """
from streamdaq.custom import measure

@measure(["x"], name="_SpawnSum")
def _spawn_sum(d):
    return sum(d["x"])
"""


def _task() -> Task:
    return Task(input=lambda: None, output=lambda *a, **k: None, name="t")


def _build_input() -> pw.Table:
    frame = pd.DataFrame({"time": [1, 2, 3], "x": [1, 2, 3]})
    return pw.debug.table_from_pandas(frame)


def _resume_input() -> pw.Table:
    # event times span pre- and post-watermark windows
    frame = pd.DataFrame({"time": [100, 1100, 2100, 3100], "value": [1, 2, 3, 4]})
    return pw.debug.table_from_pandas(frame)


def _input_with_deletion() -> pw.Table:
    return pw.debug.table_from_markdown(
        """
          | value | __time__ | __diff__
        1 | 5     | 2        | 1
        2 | 7     | 2        | 1
        1 | 5     | 4        | -1
        """
    )


def _grouped_input() -> pw.Table:
    # two groups share the first window; only group "a" reaches the second window
    frame = pd.DataFrame(
        {"time": [100, 200, 1100], "value": [1, 2, 3], "a_grouping_col": ["a", "b", "a"]}
    )
    return pw.debug.table_from_pandas(frame)


class TestWindowGroupBy:
    """``groupby_column`` keys windows per group via pathway's windowby ``instance``."""

    @pytest.mark.parametrize(
        "groupby_column, expected_starts",
        [("a_grouping_col", [0, 0, 1000]), (None, [0, 1000])],
        ids=["grouped", "ungrouped"],
    )
    def test_windows_are_emitted_per_group(self, groupby_column, expected_starts):
        from streamdaq.measures.any_column.count import Count

        task = Task(
            input=_grouped_input,
            output=lambda *a, **k: None,
            windowby_column="time",
            groupby_column=groupby_column,
            include_window_bounds=True,
        )
        task.add_window_checks(
            WindowDataQualityCheck("wc", Count(column="value"), ">= 1"),
            window=pw.temporal.tumbling(duration=1000),
        )

        window_table = task._Task__construct_window_pw_dag(_grouped_input())
        starts = sorted(pw.debug.table_to_pandas(window_table)["window_start"].tolist())

        assert starts == expected_starts

    def test_each_window_result_includes_its_group(self):
        from streamdaq.measures.any_column.count import Count

        task = Task(
            input=_grouped_input,
            output=lambda *a, **k: None,
            windowby_column="time",
            groupby_column="a_grouping_col",
        )
        task.add_window_checks(
            WindowDataQualityCheck("wc", Count(column="value")),
            window=pw.temporal.tumbling(duration=1000),
        )

        window_table = task._Task__construct_window_pw_dag(_grouped_input())
        rows = pw.debug.table_to_pandas(window_table)

        assert sorted(zip(rows["window_start"], rows["a_grouping_col"], rows["wc"])) == [
            (0, "a", 1),
            (0, "b", 1),
            (1000, "a", 1),
        ]

    def test_ungrouped_window_results_have_no_group_column(self):
        from streamdaq.measures.any_column.count import Count

        task = Task(input=_grouped_input, output=lambda *a, **k: None, windowby_column="time")
        task.add_window_checks(
            WindowDataQualityCheck("wc", Count(column="value")),
            window=pw.temporal.tumbling(duration=1000),
        )

        window_table = task._Task__construct_window_pw_dag(_grouped_input())

        assert "a_grouping_col" not in window_table.column_names()


class TestAddChecks:
    def test_instant_checks_only(self):
        from streamdaq.checks.instant.any_column.in_range import InRange

        check = InRange(name="ic", column="value", low=0, high=10)
        task = _task().add_checks(check)

        assert task.instant_checks == [check]
        assert task.window_checks == []
        assert task.window is None

    def test_instant_and_window_checks(self):
        from streamdaq.checks.instant.any_column.in_range import InRange
        from streamdaq.measures.any_column.count import Count

        instant_check = InRange(name="ic", column="value", low=0, high=10)
        window_check = WindowDataQualityCheck("wc", Count(column="value"))
        window = pw.temporal.tumbling(duration=1000)
        task = _task().add_checks(instant_check, window_check, window=window)

        assert task.instant_checks == [instant_check]
        assert task.window_checks == [window_check]
        assert task.window is window


class TestResumeFromWatermark:
    """A resume watermark filters instant rows and shifts the window origin."""

    def test_instant_dag_filters_rows_at_or_after_watermark(self):
        from streamdaq.checks.instant.any_column.in_range import InRange

        task = Task(
            input=_resume_input,
            output=lambda *a, **k: None,
            windowby_column="time",
        )
        task.add_instant_checks(InRange(name="ic", column="value", low=0, high=1000))
        task._resume_instant_watermark = 2000

        instant_table = task._Task__construct_instant_pw_dag(_resume_input())
        times = sorted(pw.debug.table_to_pandas(instant_table)["time"].tolist())

        assert times == [2100, 3100]  # rows before the watermark are skipped

    def test_window_dag_uses_watermark_as_origin(self):
        from streamdaq.checks.window.base import WindowDataQualityCheck
        from streamdaq.measures.any_column.count import Count

        task = Task(
            input=_resume_input,
            output=lambda *a, **k: None,
            windowby_column="time",
            include_window_bounds=True,
        )
        task.add_window_checks(
            WindowDataQualityCheck("wc", Count(column="value"), ">= 1"),
            window=pw.temporal.tumbling(duration=1000),
        )
        task._resume_window_watermark = 2000

        window_table = task._Task__construct_window_pw_dag(_resume_input())
        starts = sorted(pw.debug.table_to_pandas(window_table)["window_start"].tolist())

        assert starts == [2000, 3000]  # no windows before the origin watermark

    def test_no_watermark_keeps_all_rows_and_windows(self):
        from streamdaq.checks.window.base import WindowDataQualityCheck
        from streamdaq.measures.any_column.count import Count

        task = Task(
            input=_resume_input,
            output=lambda *a, **k: None,
            windowby_column="time",
            include_window_bounds=True,
        )
        task.add_window_checks(
            WindowDataQualityCheck("wc", Count(column="value"), ">= 1"),
            window=pw.temporal.tumbling(duration=1000),
        )
        # resume watermarks default to None (fresh start)

        window_table = task._Task__construct_window_pw_dag(_resume_input())
        starts = sorted(pw.debug.table_to_pandas(window_table)["window_start"].tolist())

        assert starts == [0, 1000, 2000, 3000]  # every window is emitted


class TestAppendOnlyInput:
    @pytest.fixture(autouse=True)
    def clear_graph(self):
        # pw.run executes every output in the global graph, including earlier tests' ones
        G.clear()
        yield
        G.clear()

    def _run(self, **task_kwargs) -> list[tuple[int, bool]]:
        from streamdaq.checks.instant.any_column.in_range import InRange

        rows = []

        def output(table):
            pw.io.subscribe(
                table,
                lambda key, row, time, is_addition: rows.append((row["value"], is_addition)),
            )

        task = Task(input=_input_with_deletion, output=output, **task_kwargs)
        task.add_instant_checks(InRange(name="ic", column="value", low=0, high=10))
        task._pw_task_worker_function()
        return rows

    def test_input_is_append_only_by_default(self):
        with pytest.raises(ValueError, match="Expected table to be append-only"):
            self._run()

    def test_input_with_deletions_runs_when_disabled(self):
        rows = self._run(append_only_input=False)
        assert sorted(rows) == [(5, False), (5, True), (7, True)]


class TestTaskGracefullyKill:
    def test_no_op_when_process_never_started(self):
        task = _task()
        with patch("streamdaq.tasks.base.gracefully_kill") as mock_kill:
            task.gracefully_kill(timeout_seconds=5)
        mock_kill.assert_not_called()

    def test_delegates_to_orchestration_kill_when_process_exists(self):
        task = _task()
        task._pw_process = MagicMock()
        with patch("streamdaq.tasks.base.gracefully_kill") as mock_kill:
            task.gracefully_kill(timeout_seconds=5)
        mock_kill.assert_called_once_with(task._pw_process, 5)


class TestSpawnedWorker:
    def test_runs_real_task_in_spawned_worker(self, tmp_path):
        measure_file = tmp_path / "spawn_measure.py"
        measure_file.write_text(_MEASURE_FILE)
        output_file = tmp_path / "out.jsonl"
        window_output = tmp_path / "out_window.jsonl"

        load_additional_files(str(measure_file))
        check = WindowDataQualityCheck(_CHECK_NAME, MEASURE_REGISTRY[_MEASURE_NAME](), ">= 0")
        task = Task(
            input=_build_input,
            output=pw.io.jsonlines.write,
            output_kwargs={"filename": str(output_file)},
            windowby_column="time",
            files_path=str(measure_file),
        )
        task.add_window_checks(check, window=pw.temporal.tumbling(duration=10))

        payload = dill.dumps(task)
        ctx = multiprocessing.get_context("spawn")
        process = ctx.Process(target=_run_task_in_worker, args=(str(measure_file), payload))
        process.start()
        try:
            process.join(timeout=_WORKER_JOIN_TIMEOUT_SECONDS)
        finally:
            if process.is_alive():
                process.terminate()
                process.join()

        assert process.exitcode == 0

        lines = [line for line in window_output.read_text().splitlines() if line.strip()]
        assert len(lines) == 1
        assert json.loads(lines[0])[_CHECK_NAME] is True


class TestOutputKwargsWithSuffix:
    @pytest.mark.parametrize(
        "output_kwargs, suffix, expected",
        [
            ({"filename": "out.jsonl"}, "window", {"filename": "out_window.jsonl"}),
            ({"filename": "d/out.jsonl"}, "inactivity", {"filename": "d/out_inactivity.jsonl"}),
            ({"topic_name": "results"}, "window", {"topic_name": "results_window"}),
            ({"topic": "results"}, "inactivity", {"topic": "results_inactivity"}),
            ({"table_name": "results"}, "window", {"table_name": "results_window"}),
        ],
    )
    def test_suffixes_the_destination_key(self, output_kwargs, suffix, expected):
        task = Task(input=lambda: None, output=lambda *a, **k: None, output_kwargs=output_kwargs)
        assert task._output_kwargs_with_suffix(suffix) == expected

    def test_preserves_other_kwargs(self):
        task = Task(
            input=lambda: None,
            output=lambda *a, **k: None,
            output_kwargs={"filename": "out.jsonl", "extra": 1},
        )
        assert task._output_kwargs_with_suffix("window") == {
            "filename": "out_window.jsonl",
            "extra": 1,
        }

    def test_no_known_destination_key_returns_a_copy(self):
        output_kwargs = {"unrelated": "value"}
        task = Task(input=lambda: None, output=lambda *a, **k: None, output_kwargs=output_kwargs)
        result = task._output_kwargs_with_suffix("window")
        assert result == output_kwargs
        assert result is not output_kwargs  # a copy, not the same dict


class TestInactivityDetectionSetup:
    def test_returns_none_when_no_params(self):
        task = Task(input=lambda: None, output=lambda *a, **k: None)
        assert task._Task__set_up_inactivity_detection(MagicMock()) is None

    def test_delegates_to_pathway(self):
        task = Task(
            input=lambda: None,
            output=lambda *a, **k: None,
            inactivity_detection_params={
                "allowed_inactivity_period_sec": 5,
                "refresh_rate_sec": 2,
                "groupby_column": None,
            },
        )

        mock_table = MagicMock(spec=pw.Table)
        result = task._Task__set_up_inactivity_detection(mock_table)

        mock_table.assert_append_only.assert_called_once_with()
        append_only_table = mock_table.assert_append_only.return_value
        append_only_table.inactivity_detection.assert_called_once()
        passed = append_only_table.inactivity_detection.call_args.kwargs
        assert isinstance(passed["allowed_inactivity_period"], pw.Duration)
        assert passed["allowed_inactivity_period"] == pw.Duration(seconds=5)
        assert passed["refresh_rate"] == pw.Duration(seconds=2)
        assert result is append_only_table.inactivity_detection.return_value


class TestImplicitChecks:
    """The worker expands implicit checks with the types of the table it reads."""

    def _run(self, tmp_path, task: Task) -> tuple[list[dict], list[dict]]:
        """The instant and the window results, without the columns every result has."""
        task.output = pw.io.jsonlines.write
        task.output_kwargs = {"filename": str(tmp_path / "q.jsonl")}
        task.include_streamdaq_metadata = False
        task.include_window_bounds = False
        task._pw_task_worker_function()
        results = []
        for name in ("q.jsonl", "q_window.jsonl"):
            rows = [json.loads(line) for line in (tmp_path / name).read_text().splitlines()]
            results.append(
                [{k: v for k, v in row.items() if k not in ("time", "diff")} for row in rows]
            )
        return tuple(results)

    def test_an_api_task_gets_a_result_per_column(self, tmp_path):
        records = [
            {"ts": 1, "plant": "p", "a": 1, "b": 50},
            {"ts": 2, "plant": "p", "a": 3, "b": 70},
        ]
        path = tmp_path / "in.jsonl"
        path.write_text("".join(json.dumps(record) + "\n" for record in records))
        text = {**_INT_FIELD, "type": "str"}
        schema = {"ts": _INT_FIELD, "plant": text, "a": _INT_FIELD, "b": _INT_FIELD}
        mean = {"type": "Mean", "params": {"column": "@numeric"}}
        config = TaskConfig(
            name="t",
            input={
                "type": "jsonlines",
                "params": {"path": str(path), "mode": "static", "schema": schema},
            },
            output={"type": "jsonlines", "params": {"filename": "unused"}},
            instant_checks=[
                {
                    "name": "ok",
                    "check_class": "InRange",
                    "params": {"column": "@numeric", "low": 0, "high": 10},
                }
            ],
            window_checks_config={
                "windowby_column": "ts",
                "groupby_column": "plant",
                "window": {"type": "tumbling", "params": {"duration": 10}},
                "checks": [{"name": "mean", "measure": mean, "must_be": ">= 10"}],
            },
        )
        instant, window = self._run(tmp_path, build_task(config))
        assert sorted(instant, key=lambda row: row["ts"]) == [
            {**record, "ok_a": True, "ok_b": False} for record in records
        ]
        assert window == [{"plant": "p", "mean_a": False, "mean_b": True}]

    def test_a_column_that_can_be_null_only_gets_the_checks_that_support_it(self, tmp_path):
        def read() -> pw.Table:
            schema = pw.schema_from_types(ts=int, a=int, b=int | None)
            return pw.debug.table_from_rows(schema, [(1, 4, 6), (2, 6, None)])

        task = Task(input=read, output=print, windowby_column="ts").add_checks(
            InRange("ok", "@numeric", 0, 10),
            WindowDataQualityCheck("mean", Mean("@numeric")),
            WindowDataQualityCheck("missing", MissingCount("@numeric")),
            window=pw.temporal.tumbling(duration=10),
        )
        instant, window = self._run(tmp_path, task)
        assert [set(row) for row in instant] == [{"ts", "a", "b", "ok_a"}] * 2
        assert window == [{"mean_a": 5.0, "missing_a": 0, "missing_b": 1}]


class TestSchemaCheck:
    """A `SchemaCheck` sends valid records to the checks and alerts to `*_schema_alerts`."""

    _SCHEMA = {"t": {"type": "float", "required": True, "nullable": False}}

    def _source(self, tmp_path, lines: list[str]):
        path = tmp_path / "in.jsonl"
        path.write_text("\n".join(lines) + "\n")
        return JsonlinesSource({"path": str(path), "mode": "static", "schema": self._SCHEMA})

    def test_add_checks_keeps_the_schema_check(self, tmp_path):
        check = SchemaCheck()
        task = Task(input=self._source(tmp_path, []), output=print).add_checks(check)
        assert task.schema_check is check

    def test_a_task_has_at_most_one(self, tmp_path):
        task = Task(input=self._source(tmp_path, []), output=print).add_checks(SchemaCheck())
        with pytest.raises(ValueError, match="at most one SchemaCheck"):
            task.add_checks(SchemaCheck())

    def test_an_input_that_cannot_read_raw_messages_is_rejected(self, tmp_path):

        with pytest.raises(ValueError, match="reads raw messages"):
            Task(input=ParquetSource({"path": "x"}), output=print).add_checks(SchemaCheck())
        # Built directly, as the API does, it's checked too
        with pytest.raises(ValueError, match="reads raw messages"):
            Task(input=lambda: None, output=print, schema_check=SchemaCheck())

    def test_alerts_are_written_next_to_the_results(self, tmp_path):

        task = Task(
            name="t",
            input=self._source(tmp_path, ['{"t": 1.0}', '{"t": "hot"}']),
            output=pw.io.jsonlines.write,
            output_kwargs={"filename": str(tmp_path / "q.jsonl")},
        ).add_checks(InRange(name="t_ok", column="t", low=0, high=5), SchemaCheck())
        task._pw_task_worker_function()

        results = [json.loads(line) for line in (tmp_path / "q.jsonl").read_text().splitlines()]
        alerts = [
            json.loads(line)
            for line in (tmp_path / "q_schema_alerts.jsonl").read_text().splitlines()
        ]
        assert [(row["t"], row["t_ok"]) for row in results] == [(1.0, True)]
        assert [alert["issues"][0]["kind"] for alert in alerts] == ["type_mismatch"]
        assert alerts[0]["_streamdaq_metadata"] == {
            "task_name": "t",
            "task_version": 1,
            "contract_version": 1,
        }

    def test_task_output_sends_alerts_to_meta_stream_and_errors_only(self, tmp_path):
        written = {}

        def write(table, filename):
            written[filename] = table

        output = TaskOutput(
            meta_stream=write,
            meta_stream_kwargs={"filename": "meta.jsonl"},
            errors_only=write,
            errors_only_kwargs={"filename": "errors.jsonl"},
            valid_only=write,
            valid_only_kwargs={"filename": "valid.jsonl"},
        )
        task = Task(input=self._source(tmp_path, ['{"t": 1.0}']), output=output)
        task.add_checks(SchemaCheck())
        task._pw_task_worker_function()
        assert {"meta_schema_alerts.jsonl", "errors_schema_alerts.jsonl"} <= set(written)
        assert "valid_schema_alerts.jsonl" not in written


class TestSchemaInference:
    """`_start_pw_process` infers the input's schema before spawning the worker."""

    def test_the_contract_is_inferred_before_the_worker_starts(self):
        source = JsonlinesSource({"path": "x", "infer_schema": {"sample_size": 5}})
        task = Task(input=source, output=print, files_path="user_files")
        with (
            patch("streamdaq.tasks.base.sample_records", return_value=[{"a": 1}]) as sample,
            patch("streamdaq.tasks.base.multiprocessing.Process"),
        ):
            task._start_pw_process()
        sample.assert_called_once_with(
            source, sample_size=5, timeout_seconds=20, files_path="user_files"
        )
        assert list(source.contract.fields) == ["a"]

    def test_a_declared_schema_is_not_inferred(self):
        source = JsonlinesSource({"path": "x", "schema": {"a": _INT_FIELD}})
        task = Task(input=source, output=print)
        with (
            patch("streamdaq.tasks.base.sample_records") as sample,
            patch("streamdaq.tasks.base.multiprocessing.Process"),
        ):
            task._start_pw_process()
        sample.assert_not_called()


class TestSchemaEvolution:
    """The worker reports an evolved contract on the queue it was started with."""

    _EVOLVE = {"after_n": 2, "policies": [{}]}

    def _task(self, tmp_path, lines: list[str], kind: str) -> Task:
        path = tmp_path / "in.jsonl"
        path.write_text("\n".join(lines) + "\n")
        schema = {"ts": _INT_FIELD, "t": _INT_FIELD, "extra": _INT_FIELD}
        return Task(
            name="t",
            input=JsonlinesSource({"path": str(path), "mode": "static", "schema": schema}),
            output=pw.io.jsonlines.write,
            output_kwargs={"filename": str(tmp_path / "q.jsonl")},
        ).add_checks(
            InRange(name="t_ok", column="t", low=0, high=5),
            SchemaCheck(on_violations={f"on_{kind}": {"evolve": self._EVOLVE}}),
        )

    @pytest.mark.parametrize("evolves", [True, False])
    def test_only_an_evolving_check_gets_a_queue(self, tmp_path, evolves):
        task = self._task(tmp_path, [], "missing")
        if not evolves:
            task.schema_check = SchemaCheck()
        with patch("streamdaq.tasks.base.multiprocessing.Process") as process:
            task._start_pw_process()
        assert (task._evolutions is not None) is evolves
        assert process.call_args.kwargs["args"][-1] is task._evolutions

    def test_the_contract_crosses_the_process_boundary(self, tmp_path):
        lines = ['{"ts": 1, "t": 1, "extra": 1, "new": 1}'] * 2
        ctx = multiprocessing.get_context("spawn")
        evolutions = ctx.Queue()
        payload = dill.dumps(self._task(tmp_path, lines, "unexpected"))
        process = ctx.Process(target=_run_task_in_worker, args=(None, payload, evolutions))
        process.start()
        try:
            evolved = evolutions.get(timeout=60)
        finally:
            process.join(60)
        assert process.exitcode == 0
        assert (evolved.version, list(evolved.fields)) == (2, ["ts", "t", "extra", "new"])

    @pytest.mark.parametrize(
        "line, evolves", [('{"ts": 1, "t": 1}', True), ('{"ts": 1, "extra": 1}', False)]
    )
    def test_a_column_a_check_uses_is_not_dropped(self, tmp_path, line, evolves):
        task = self._task(tmp_path, [line] * 2, "missing")
        task._evolutions = queue.Queue()
        task._pw_task_worker_function()
        assert task._evolutions.empty() is not evolves

    @pytest.mark.parametrize("column", ["windowby_column", "groupby_column"])
    def test_the_window_and_group_columns_are_not_dropped(self, tmp_path, column):
        task = self._task(tmp_path, [], "missing")
        setattr(task, column, "extra")
        task._evolutions = queue.Queue()
        with patch("streamdaq.tasks.base.monitor", side_effect=StopIteration) as monitor:
            with pytest.raises(StopIteration):
                task._pw_task_worker_function()
        source, check, on_evolve, column_users = monitor.call_args.args
        evolver = Evolver(check, source.contract, column_users)
        assert {"t", "extra"} <= evolver.protected_columns

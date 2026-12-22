import multiprocessing as mp
import queue
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from streamdaq.api.models import (
    InputConfig,
    InstantCheckConfig,
    OutputConfig,
    TaskConfig,
    TaskStatus,
)
from streamdaq.io.sources import JsonlinesSource
from streamdaq.schema.base import SchemaContract, SchemaField
from streamdaq.sessions.base import Session
from streamdaq.storage.watermark_store import WatermarkStore
from streamdaq.tasks.base import Task


def _persisted_config(name: str, status: TaskStatus) -> TaskConfig:
    return TaskConfig(
        name=name,
        status=status,
        input=InputConfig(type="jsonlines", params={"path": "/tmp/data.jsonl"}),
        output=OutputConfig(type="jsonlines", params={"filename": "out.jsonl"}),
        instant_checks=[
            InstantCheckConfig(
                name="age_in_range",
                check_class="InRange",
                params={"column": "age", "low": 0, "high": 120},
            )
        ],
    )


def _write_configs(session: Session, *configs: TaskConfig) -> None:
    store = session.get_tasks_store()
    for config in configs:
        store[config.name] = config


class TestSessionClearAndRestore:
    def test_keep_preserves_the_store_across_sessions(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        writer = Session(clear=True)
        _write_configs(writer, _persisted_config("t", TaskStatus.RUNNING))
        writer.db.close()

        reader = Session(clear=False).get_tasks_store()
        assert [name for name, _ in reader.items()] == ["t"]

    def test_clear_wipes_the_store(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        writer = Session(clear=True)
        _write_configs(writer, _persisted_config("t", TaskStatus.RUNNING))
        writer.db.close()

        reader = Session(clear=True).get_tasks_store()
        assert list(reader.items()) == []

    def test_restore_resumes_only_running_tasks(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        session = Session(clear=True)
        _write_configs(
            session,
            _persisted_config("running_task", TaskStatus.RUNNING),
            _persisted_config("finished_task", TaskStatus.FINISHED),
        )

        session.restore_tasks()

        assert sorted(session.tasks) == ["running_task"]

    def test_restore_is_idempotent(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        session = Session(clear=True)
        _write_configs(session, _persisted_config("running_task", TaskStatus.RUNNING))

        session.restore_tasks()
        session.restore_tasks()

        assert list(session.tasks) == ["running_task"]


class TestSessionGracefullyKill:
    def test_kills_every_task_with_the_given_timeout(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)  # confine the session's on-disk store to a temp dir
        session = Session()
        session.tasks = {"a": MagicMock(), "b": MagicMock()}

        session.gracefully_kill(timeout_seconds=7)

        for task in session.tasks.values():
            task.gracefully_kill.assert_called_once_with(7)

    def test_no_tasks_is_a_noop(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        session = Session()

        session.gracefully_kill(timeout_seconds=7)  # must not raise


def _idle_worker() -> None:
    """Stand-in worker body: stay alive until terminated so swaps have a real child to kill."""
    time.sleep(300)


def _config(name: str = "t") -> TaskConfig:
    return TaskConfig(
        name=name,
        input=InputConfig(type="jsonlines", params={"path": "/tmp/data.jsonl"}),
        output=OutputConfig(type="jsonlines", params={"filename": "out.jsonl"}),
        instant_checks=[
            InstantCheckConfig(
                name="age_in_range",
                check_class="InRange",
                params={"column": "age", "low": 0, "high": 120},
            )
        ],
    )


class TestSessionBlueGreenSwap:
    """register_task / hotswap_task drive real worker processes and the sidecar metadata store.

    ``_start_pw_process`` is replaced so each task attaches a real, long-lived child process (a
    genuine PID to kill) without constructing the full Pathway pipeline; ``build_task`` is
    replaced with a lightweight Task so no registries/engine are exercised. The swap semantics,
    process coexistence, and metadata are the real objects under test.
    """

    def _patch_real_workers(self, monkeypatch) -> list:
        spawned: list = []
        ctx = mp.get_context("spawn")

        def fake_start(task_self):
            task_self._pw_process = ctx.Process(target=_idle_worker, daemon=True)
            task_self._pw_process.start()
            spawned.append(task_self._pw_process)

        monkeypatch.setattr(Task, "_start_pw_process", fake_start)
        monkeypatch.setattr(
            "streamdaq.sessions.base.build_task",
            lambda config, **kwargs: Task(
                input=lambda **_: None, output=lambda *_a, **_k: None, name=config.name
            ),
        )
        return spawned

    def _kill_spawned(self, spawned: list) -> None:
        for process in spawned:
            if process.is_alive():
                process.kill()
                process.join()

    def test_register_task_persists_config_and_initial_metadata(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        spawned = self._patch_real_workers(monkeypatch)
        session = Session(clear=True)
        try:
            session.register_task(_config("t"))

            assert "t" in session.tasks
            assert session.get_tasks_store()["t"].status == TaskStatus.RUNNING
            metadata = session.get_metadata_store()["t"]
            assert metadata.version == 1
            assert metadata.started_at > 0
        finally:
            self._kill_spawned(spawned)

    def test_hotswap_starts_new_then_kills_old_and_bumps_version(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        spawned = self._patch_real_workers(monkeypatch)
        session = Session(clear=True)
        try:
            session.register_task(_config("t"))
            old_task = session.tasks["t"]
            old_started_at = session.get_metadata_store()["t"].started_at

            session.hotswap_task(_config("t"))
            new_task = session.tasks["t"]
            metadata = session.get_metadata_store()["t"]

            assert new_task is not old_task
            assert new_task._pw_process.pid != old_task._pw_process.pid
            assert new_task._pw_process.is_alive()
            assert not old_task._pw_process.is_alive()
            assert metadata.version == 2
            assert metadata.started_at >= old_started_at
        finally:
            self._kill_spawned(spawned)

    def test_hotswap_failure_leaves_old_task_and_storage_untouched(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        spawned = self._patch_real_workers(monkeypatch)
        session = Session(clear=True)
        try:
            session.register_task(_config("t"))
            old_task = session.tasks["t"]

            def failing_start(task_self):
                raise RuntimeError("spawn failed")

            monkeypatch.setattr(Task, "_start_pw_process", failing_start)

            try:
                session.hotswap_task(_config("t"))
            except RuntimeError as error:
                assert str(error) == "spawn failed"
            else:
                raise AssertionError("hotswap_task should have raised")

            assert session.tasks["t"] is old_task
            assert old_task._pw_process.is_alive()
            assert session.get_metadata_store()["t"].version == 1
        finally:
            self._kill_spawned(spawned)


class TestSessionWatermarkCleanup:
    def test_delete_watermark_store_removes_the_task_directory(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        session = Session(clear=True)

        watermark_path = session._get_watermark_path("t")
        store = WatermarkStore(watermark_path)
        store.advance_window_to(1000)
        store.close()
        assert Path(watermark_path).exists()

        session.delete_watermark_store("t")

        assert not Path(watermark_path).exists()

    def test_delete_watermark_store_is_a_noop_when_absent(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        session = Session(clear=True)

        session.delete_watermark_store("never_created")


class TestSessionConstruction:
    def test_duplicate_task_names_are_rejected(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        duplicate = [
            Task(input=lambda **_: None, output=lambda *_a, **_k: None, name="dup"),
            Task(input=lambda **_: None, output=lambda *_a, **_k: None, name="dup"),
        ]
        with pytest.raises(ValueError, match="duplicate task names"):
            Session(tasks=duplicate)

    def test_unnamed_task_is_rejected(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        unnamed = Task(input=lambda **_: None, output=lambda *_a, **_k: None)
        with pytest.raises(ValueError, match="needs a name"):
            Session(tasks=[unnamed])

    def test_unnamed_and_duplicate_tasks_report_the_missing_name(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        tasks = [
            Task(input=lambda **_: None, output=lambda *_a, **_k: None, name=name)
            for name in (None, None, "a", "a")
        ]
        with pytest.raises(ValueError, match="needs a name"):
            Session(tasks=tasks)

    def test_distinct_task_names_are_indexed_by_name(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        a = Task(input=lambda **_: None, output=lambda *_a, **_k: None, name="a")
        b = Task(input=lambda **_: None, output=lambda *_a, **_k: None, name="b")

        session = Session(tasks=[a, b])

        assert session.tasks == {"a": a, "b": b}


class TestSessionClearWipesWatermarks:
    def test_clear_removes_existing_watermark_stores(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        session = Session()
        watermark_path = session._get_watermark_path("t")
        store = WatermarkStore(watermark_path)
        store.advance_window_to(1000)
        store.close()
        session.db.close()
        assert Path(watermark_path).exists()

        cleared = Session(clear=True)

        assert not Path(watermark_path).exists()
        assert not cleared._get_watermarks_root().exists()


class TestSessionAddTasks:
    def test_adds_named_tasks(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        a = Task(input=lambda **_: None, output=lambda *_a, **_k: None, name="a")

        session = Session().add_tasks(a)

        assert session.tasks == {"a": a}

    def test_rejects_a_name_already_in_the_session(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        original = Task(input=lambda **_: None, output=lambda *_a, **_k: None, name="a")
        session = Session(tasks=[original])

        with pytest.raises(ValueError, match="duplicate task names"):
            session.add_tasks(Task(input=lambda **_: None, output=lambda *_a, **_k: None, name="a"))

        assert session.tasks == {"a": original}

    def test_rejects_duplicates_within_the_added_tasks(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        session = Session()
        tasks = [
            Task(input=lambda **_: None, output=lambda *_a, **_k: None, name="b") for _ in range(2)
        ]

        with pytest.raises(ValueError, match="duplicate task names"):
            session.add_tasks(*tasks)

    def test_rejects_an_unnamed_task(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        session = Session()
        unnamed = Task(input=lambda **_: None, output=lambda *_a, **_k: None)

        with pytest.raises(ValueError, match="needs a name"):
            session.add_tasks(unnamed)

        assert session.tasks == {}

    def test_tasks_before_a_rejected_one_stay_added(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        session = Session()
        valid = Task(input=lambda **_: None, output=lambda *_a, **_k: None, name="c")
        unnamed = Task(input=lambda **_: None, output=lambda *_a, **_k: None)

        with pytest.raises(ValueError, match="needs a name"):
            session.add_tasks(valid, unnamed)

        assert session.tasks == {"c": valid}


_INT = {"type": "int", "required": True, "nullable": False}
_EVOLVE = {"evolve": {"after_n": 1, "policies": [{}]}}


class TestSessionContracts:
    """A configured task's contract is stored, and kept until its input config changes."""

    @pytest.fixture
    def session(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)

        def fake_start(task):
            # As the real start does: an undeclared schema is inferred, and there's a queue
            if task.input.contract is None:
                task.input.contract = SchemaContract.from_params({"inferred": _INT})
            task._evolutions = queue.Queue()

        monkeypatch.setattr(Task, "_start_pw_process", fake_start)
        session = Session(clear=True)
        yield session
        session.db.close()

    @staticmethod
    def _config(schema: dict | None = None, path: str = "a.jsonl", high: int = 9) -> TaskConfig:
        params = {"path": path} if schema is None else {"path": path, "schema": schema}
        return TaskConfig(
            name="t",
            input=InputConfig(type="jsonlines", params=params),
            output=OutputConfig(type="jsonlines", params={"filename": "out.jsonl"}),
            instant_checks=[
                InstantCheckConfig(
                    name="ok",
                    check_class="InRange",
                    params={"column": "a", "low": 0, "high": high},
                )
            ],
            schema_check={"on_violations": {"on_unexpected": _EVOLVE}},
        )

    @staticmethod
    def _evolve(session: Session) -> SchemaContract:
        """Has the running worker report the next contract, and applies it."""
        task = session.tasks["t"]
        new = SchemaField(type="int", required=False, nullable=False)
        evolved = task.input.contract.evolve({"new": new})
        task._evolutions.put(evolved)
        session.apply_evolutions()
        return evolved

    @pytest.mark.parametrize("schema, field", [({"a": _INT}, "a"), (None, "inferred")])
    def test_the_contract_a_task_starts_with_is_stored(self, session, schema, field):
        session.register_task(self._config(schema))
        assert list(session.get_contracts_store()["t"].fields) == [field]

    def test_an_evolution_hot_swaps_the_task_onto_the_new_contract(self, session):
        old = session.register_task(self._config({"a": _INT}))
        evolved = self._evolve(session)
        assert session.tasks["t"] is not old
        assert session.tasks["t"].input.contract == evolved
        assert session.get_contracts_store()["t"] == evolved
        assert session.get_metadata_store()["t"].version == 2

    def test_without_an_evolution_nothing_is_swapped(self, session):
        task = session.register_task(self._config({"a": _INT}))
        session.apply_evolutions()
        assert session.tasks["t"] is task

    def test_a_task_that_cannot_evolve_is_skipped(self, session):
        task = session.register_task(self._config({"a": _INT}))
        task._evolutions = None
        session.apply_evolutions()
        assert session.tasks["t"] is task

    def test_a_failed_swap_is_logged_and_the_task_keeps_running(self, session, monkeypatch):
        task = session.register_task(self._config({"a": _INT}))
        monkeypatch.setattr(session, "hotswap_task", MagicMock(side_effect=ValueError("boom")))
        with patch("streamdaq.sessions.base.logger") as logger:
            self._evolve(session)
        logger.warning.assert_called_once()
        assert session.tasks["t"] is task

    @pytest.mark.parametrize("schema", [{"a": _INT}, None])
    def test_a_repost_with_the_same_input_keeps_the_evolved_contract(self, session, schema):
        session.register_task(self._config(schema))
        evolved = self._evolve(session)
        assert session.hotswap_task(self._config(schema, high=5)).input.contract == evolved

    def test_a_repost_with_a_new_schema_replaces_the_evolved_contract(self, session):
        session.register_task(self._config({"a": _INT}))
        self._evolve(session)
        contract = session.hotswap_task(self._config({"b": _INT})).input.contract
        assert (list(contract.fields), contract.version) == (["b"], 1)
        assert session.get_contracts_store()["t"] == contract

    def test_a_repost_with_another_path_infers_again(self, session):
        session.register_task(self._config())
        self._evolve(session)
        contract = session.hotswap_task(self._config(path="b.jsonl")).input.contract
        assert (list(contract.fields), contract.version) == (["inferred"], 1)

    def test_a_repost_without_a_contract_forgets_the_stored_one(self, session, monkeypatch):
        session.register_task(self._config({"a": _INT}))
        monkeypatch.setattr(Task, "_start_pw_process", lambda task: None)
        session.hotswap_task(self._config(path="b.jsonl"))
        assert "t" not in session.get_contracts_store()

    def test_a_failed_start_keeps_the_stored_contract(self, session, monkeypatch):
        session.register_task(self._config({"a": _INT}))
        evolved = self._evolve(session)
        monkeypatch.setattr(Task, "_start_pw_process", MagicMock(side_effect=ValueError("boom")))
        with pytest.raises(ValueError, match="boom"):
            session.hotswap_task(self._config({"b": _INT}))
        assert session.get_contracts_store()["t"] == evolved

    @pytest.mark.parametrize("schema", [{"a": _INT}, None])
    def test_a_restored_task_resumes_on_the_evolved_contract(self, session, schema):
        session.register_task(self._config(schema))
        evolved = self._evolve(session)
        session.tasks.clear()  # as a new session on the same store would start
        session.restore_tasks()
        assert session.tasks["t"].input.contract == evolved

    def test_a_task_that_cannot_be_restored_is_logged_and_skipped(self, session, monkeypatch):
        _write_configs(session, _persisted_config("bad", TaskStatus.RUNNING))
        monkeypatch.setattr(
            "streamdaq.sessions.base.build_task", MagicMock(side_effect=ValueError("boom"))
        )
        with patch("streamdaq.sessions.base.logger") as logger:
            session.restore_tasks()
        logger.warning.assert_called_once()
        assert session.tasks == {}

    def test_a_python_task_ignores_and_leaves_the_stored_contracts(self, session):
        stored = SchemaContract.from_params({"old": _INT})
        session.get_contracts_store()["py"] = stored
        source = JsonlinesSource({"path": "x", "schema": {"a": _INT}})
        session.add_tasks(Task(input=source, output=print, name="py")).start()
        assert list(source.contract.fields) == ["a"]
        assert session.get_contracts_store()["py"] == stored

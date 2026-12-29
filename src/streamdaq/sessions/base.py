import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from queue import Empty
from typing import Self

import lmdb

from streamdaq.api.engine import build_task
from streamdaq.api.models import TaskConfig, TaskMetadata, TaskStatus
from streamdaq.api.utils import SWAP_KILL_TIMEOUT_SECONDS
from streamdaq.io.sources import BaseSource
from streamdaq.logging.utils import get_logger
from streamdaq.schema.base import SchemaContract
from streamdaq.storage.codecs.pydantic_codec import PydanticCodec
from streamdaq.storage.namespace_store import NamespaceStore
from streamdaq.tasks.base import Task

logger = get_logger(__name__)


@dataclass
class Session:
    tasks: list[Task] = field(default_factory=list)
    name: str | None = None
    files_path: str | None = None
    root_path: str = "./"
    clear: bool = False

    def __post_init__(self):
        tasks, self.tasks = self.tasks, {}
        self.add_tasks(*tasks)
        self.root_path = Path(self.root_path).resolve()
        self._handle_clear_flag()
        self._set_up_db()

    def _handle_clear_flag(self) -> None:
        if not self.clear:
            return

        paths_to_clear: list[Path] = [self._get_db_path(), self._get_watermarks_root()]
        for path_to_clear in paths_to_clear:
            if path_to_clear.exists():
                shutil.rmtree(path_to_clear)

    def _set_up_db(self) -> None:
        db_path = str(self._get_db_path())
        os.makedirs(db_path, exist_ok=True)
        self.db = lmdb.open(db_path, max_dbs=16)

    def add_tasks(self, *tasks: Task) -> Self:
        """Add tasks to the session, one by one. Each needs a name, unique within the session.

        Tasks are identified by their names, e.g. in the session's stores and watermark paths.
        If a task is rejected, the tasks before it in the same call have already been added.
        """
        for task in tasks:
            if task.name is None:
                raise ValueError(
                    "Every task in a session needs a name."
                    "Please set the 'name' attribute of the task before adding it to the session. "
                )
            if task.name in self.tasks:
                raise ValueError(
                    f"Cannot have duplicate task names in a session: a task named '{task.name}' "
                    "is already in it. Please use unique task names."
                )
            self.tasks[task.name] = task
        return self

    def restore_tasks(self) -> Self:
        """Re-materialize tasks that a previous session left running, from the persisted store.

        Only tasks persisted as ``RUNNING`` are resumed; finished or errored ones stay in the
        store untouched. Any ``--files`` custom code must already be loaded so their
        configurations can be rebuilt.
        """

        tasks_store = self.get_tasks_store()
        metadata_store = self.get_metadata_store()
        for name, config in tasks_store.items():
            if config.status != TaskStatus.RUNNING or name in self.tasks:
                continue
            version = metadata_store[name].version if name in metadata_store else 1
            try:
                task = build_task(
                    config,
                    files_path=self.files_path,
                    watermark_path=self._get_watermark_path(name),
                    version=version,
                )
                # Resumes on the contract it ran with, so an evolution isn't lost
                if isinstance(task.input, BaseSource):
                    task.input.contract = (
                        self.get_contracts_store().get(name) or task.input.contract
                    )
                self.add_tasks(task)
            except Exception as error:
                logger.warning("Skipping resume of task '%s': %s", name, error)
        return self

    def start(self) -> Self:
        for task in self.tasks.values():
            task.files_path = self.files_path
            if task._pw_process is None or not task._pw_process.is_alive():
                task._start_pw_process()
        return self

    def _start_task(self, task: Task, config: TaskConfig) -> None:
        """Starts a configured task's worker, then stores the contract it started with."""
        source = task.input
        contracts_store = self.get_contracts_store()
        # The stored contract, maybe an evolved one, holds until the task's input config changes
        previous = self.get_tasks_store().get(task.name)
        if isinstance(source, BaseSource) and previous and previous.input == config.input:
            source.contract = contracts_store.get(task.name) or source.contract
        task._start_pw_process()
        # Stored after the start, which is where an inferred contract is set
        if isinstance(source, BaseSource) and source.contract is not None:
            contracts_store[task.name] = source.contract
        elif task.name in contracts_store:
            del contracts_store[task.name]

    def apply_evolutions(self) -> None:
        """Hot-swaps every task whose worker evolved its contract, onto the evolved contract."""
        for name, task in list(self.tasks.items()):
            if task._evolutions is None:
                continue
            try:
                evolved = task._evolutions.get_nowait()
            except Empty:
                continue
            # Stored first: the new worker starts on the stored contract, and so does a restart
            self.get_contracts_store()[name] = evolved
            try:
                self.hotswap_task(self.get_tasks_store()[name])
            except Exception as error:
                logger.warning("Could not evolve task '%s': %s", name, error)

    def get_tasks_store(self) -> NamespaceStore:
        """The persistent store of task configurations owned by this session."""
        return NamespaceStore(self.db, "api_tasks", PydanticCodec(TaskConfig))

    def get_metadata_store(self) -> NamespaceStore:
        """The persistent store of server-owned task metadata (version, start time)."""
        return NamespaceStore(self.db, "api_task_meta", PydanticCodec(TaskMetadata))

    def get_contracts_store(self) -> NamespaceStore:
        """The persistent store of each task's schema contract, declared or inferred."""
        return NamespaceStore(self.db, "schema_contracts", PydanticCodec(SchemaContract))

    def _get_watermarks_root(self) -> Path:
        """The directory under which every task's watermark store lives."""
        return self.root_path / ".internals" / "watermarks"

    def _get_db_path(self) -> Path:
        """The directory under which the orchestrator's embedded store lives."""
        return self.root_path / ".streamdaq_db"

    def _get_watermark_path(self, task_name: str) -> str:
        """The task's watermark store path, reused across versions of the same task."""
        return str(self._get_watermarks_root() / task_name)

    def delete_watermark_store(self, task_name: str) -> None:
        """Remove the task's watermark store."""
        watermark_path = Path(self._get_watermark_path(task_name))
        if watermark_path.exists():
            shutil.rmtree(watermark_path)

    def register_task(self, config: TaskConfig) -> Task:
        """Build, persist, and start a brand-new task."""
        config.status = TaskStatus.RUNNING
        version = 1
        task = build_task(
            config,
            files_path=self.files_path,
            watermark_path=self._get_watermark_path(config.name),
            version=version,
        )
        self._start_task(task, config)

        self.tasks[config.name] = task
        self.get_tasks_store()[config.name] = config
        self.get_metadata_store()[config.name] = TaskMetadata(version=version)
        return task

    def hotswap_task(self, config: TaskConfig) -> Task:
        """Restart a running task by starting a new worker, then killing the old one."""
        name = config.name
        old_task = self.tasks.get(name)
        metadata_store = self.get_metadata_store()
        previous_version = metadata_store[name].version if name in metadata_store else 0
        version = previous_version + 1

        config.status = TaskStatus.RUNNING
        new_task = build_task(
            config,
            files_path=self.files_path,
            watermark_path=self._get_watermark_path(name),
            version=version,
        )
        self._start_task(new_task, config)

        self.tasks[name] = new_task
        self.get_tasks_store()[name] = config
        metadata_store[name] = TaskMetadata(version=version)

        if old_task is not None:
            old_task.gracefully_kill(SWAP_KILL_TIMEOUT_SECONDS)
        return new_task

    def sync_task_statuses(self) -> None:
        """Reconcile persisted RUNNING statuses with the actual liveness of their processes."""
        store = self.get_tasks_store()
        for name, config in store.items():
            if config.status != TaskStatus.RUNNING:
                continue
            task = self.tasks.get(name)
            if task is None or task._pw_process is None:
                continue
            if not task._pw_process.is_alive():
                config.status = TaskStatus.FINISHED
                store[name] = config

    def _has_running_tasks(self) -> bool:
        return any(
            task._pw_process is not None and task._pw_process.is_alive()
            for task in self.tasks.values()
        )

    def gracefully_kill(self, timeout_seconds: int) -> None:
        for task in self.tasks.values():
            task.gracefully_kill(timeout_seconds)

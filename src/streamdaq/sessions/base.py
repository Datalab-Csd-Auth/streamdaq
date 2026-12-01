import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from queue import Empty as EmptyQueueException
from typing import Self

import lmdb

from streamdaq.api.engine import build_task
from streamdaq.api.models import TaskConfig, TaskMetadata, TaskStatus
from streamdaq.api.utils import SWAP_KILL_TIMEOUT_SECONDS
from streamdaq.logging.utils import get_logger
from streamdaq.schema.contract import (
    SchemaContract,
    ViolationCounter,
    get_contracts_store,
    get_violations_store,
)
from streamdaq.schema.evolution import count_violations, decide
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
    schema_evolution: bool = False  # set by `streamdaq serve`, which runs the evolution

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
                self.add_tasks(
                    build_task(
                        config,
                        files_path=self.files_path,
                        watermark_path=self._get_watermark_path(name),
                        version=version,
                    )
                )
            except Exception as error:
                print(f"⚠️  Skipping resume of task '{name}': {error}")
        return self

    def start(self) -> Self:
        for task in self.tasks.values():
            task.files_path = self.files_path
            if task._pw_process is None or not task._pw_process.is_alive():
                self._resolve_contract(task)
                task._start_pw_process()
        return self

    def get_tasks_store(self) -> NamespaceStore:
        """The persistent store of task configurations owned by this session."""
        return NamespaceStore(self.db, "api_tasks", PydanticCodec(TaskConfig))

    def get_metadata_store(self) -> NamespaceStore:
        """The persistent store of server-owned task metadata (version, start time)."""
        return NamespaceStore(self.db, "api_task_meta", PydanticCodec(TaskMetadata))

    def get_contracts_store(self) -> NamespaceStore[SchemaContract]:
        """The persistent store of every task's current schema contract."""
        return get_contracts_store(self.db)

    def get_violations_store(self) -> NamespaceStore[ViolationCounter]:
        """The persistent store of schema violation counters, keyed by task, kind and field."""
        return get_violations_store(self.db)

    def _resolve_contract(self, task: Task) -> None:
        """Sets the task's schema contract: the stored one, else a new declared/sniffed/hybrid v1.

        Resolving here, before the worker starts, means restarts and hot-swaps never sniff again.
        """
        if task.schema_config is None:
            return
        contracts_store = self.get_contracts_store()
        contract = contracts_store.get(task.name)
        if contract is None:
            task.input.files_path = self.files_path
            contract, conflicts = task.build_contract()
            for conflict in conflicts:
                logger.warning(f"Task '{task.name}': {conflict}")
        contract.require(task.referenced_columns())
        contracts_store[task.name] = contract
        task.contract = contract
        task._schema_evolution = self.schema_evolution and bool(task.schema_config.evolution)
        if task.schema_config.evolution and not self.schema_evolution:
            logger.warning(
                f"Task '{task.name}': schema evolution only runs under `streamdaq serve`; "
                "its 'evolution' settings are ignored."
            )

    def delete_schema_state(self, task_name: str) -> None:
        """Remove the task's schema contract and violation counters."""
        contracts_store = self.get_contracts_store()
        if task_name in contracts_store:
            del contracts_store[task_name]
        self._delete_violation_counters(task_name)

    def _delete_violation_counters(self, task_name: str) -> None:
        store = self.get_violations_store()
        keys = [key for key, counter in store.items() if counter.task == task_name]
        for key in keys:
            del store[key]

    def evolve_schemas(self) -> None:
        """Counts the violations the workers sent, and evolves each task's contract when its
        policies accept a change, by hot-swapping the task.

        Only tasks with a stored configuration (created through the API) can be hot-swapped.
        """
        tasks_store = self.get_tasks_store()
        contracts_store = self.get_contracts_store()
        violations_store = self.get_violations_store()
        for name, task in list(self.tasks.items()):
            if task._violations_queue is None or name not in tasks_store:
                continue
            contract = contracts_store[name]
            while True:
                try:
                    messages = task._violations_queue.get_nowait()
                except EmptyQueueException:
                    break
                count_violations(violations_store, name, contract.version, messages)

            evolution = task.schema_config.evolution
            protected = task.referenced_columns()
            changes = []
            for key, counter in list(violations_store.items()):
                if counter.task != name or counter.version != contract.version or counter.denied:
                    continue
                if counter.count < evolution[counter.kind].after_n:
                    continue
                decision = decide(counter, contract, evolution[counter.kind], protected)
                if decision == "deny":
                    counter.denied = True
                    violations_store[key] = counter
                elif decision == "pending":
                    counter.pending_at = counter.count
                    violations_store[key] = counter
                elif decision is not None:
                    changes.append(decision)
            if changes:
                self._evolve_task(name, contract, changes)

    def _evolve_task(self, task_name: str, contract: SchemaContract, changes: list[dict]) -> Task:
        evolved = contract.apply_changes(changes)
        self.get_contracts_store()[task_name] = evolved
        self._delete_violation_counters(task_name)
        logger.info(f"Task '{task_name}': schema contract evolved to v{evolved.version}: {changes}")
        return self.hotswap_task(self.get_tasks_store()[task_name])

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
        self._resolve_contract(task)
        task._start_pw_process()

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
        self._resolve_contract(new_task)
        new_task._start_pw_process()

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

import traceback
from typing import TYPE_CHECKING, Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status

from streamdaq.__about__ import __version__
from streamdaq.api.models import APIHeartbeat, SessionStatus, TaskConfig
from streamdaq.api.utils import API_PREFIX
from streamdaq.checks.registry import INSTANT_CHECK_REGISTRY
from streamdaq.io.sinks.registry import SINK_REGISTRY
from streamdaq.io.sources.registry import SOURCE_REGISTRY
from streamdaq.measures.registry import MEASURE_REGISTRY
from streamdaq.orchestration.utils import gracefully_kill
from streamdaq.schema.check import POLICY_GROUPS, POLICY_TYPES, EvolvePolicy
from streamdaq.temporal.windows.registry import WINDOW_REGISTRY

if TYPE_CHECKING:
    from streamdaq.sessions.base import Session

router = APIRouter(prefix=API_PREFIX)


def get_session(request: Request) -> "Session":
    """Dependency that provides the single Session owned by the running API."""
    return request.app.state.session


# https://fastapi.tiangolo.com/reference/dependencies/?h=depends
SessionDependency = Annotated["Session", Depends(get_session)]


# API Heartbeat
@router.get(
    "/heartbeat",
    response_model=APIHeartbeat,
    summary="Get API status (heartbeat)",
    tags=["Heartbeat"],
    response_description="'OK' if the API is up and running, else no response.",
)
async def health_check() -> APIHeartbeat:
    return APIHeartbeat()


# Session
@router.get(
    "/session",
    response_model=SessionStatus,
    summary="Get Session Status",
    tags=["Session"],
    response_description="Current status of the StreamDAQ engine session.",
)
async def get_session_status(session: SessionDependency) -> SessionStatus:
    """Retrieve the status of the StreamDAQ engine session.

    Returns the engine status, the number of currently active monitoring tasks, and the API
    version.
    """
    return SessionStatus(
        status="running", active_tasks_count=len(session.tasks), version=__version__
    )


# Task CRUD
@router.get(
    "/tasks",
    response_model=dict[str, TaskConfig],
    summary="List All Tasks",
    tags=["Tasks"],
    response_description="A mapping of task IDs to their current configurations.",
)
async def list_tasks(session: SessionDependency) -> dict[str, TaskConfig]:
    """Retrieve all registered tasks and their current configuration."""
    session.sync_task_statuses()
    return {name: config for name, config in session.get_tasks_store().items()}


@router.get(
    "/tasks/{task_id}",
    response_model=TaskConfig,
    summary="Get Task by ID",
    tags=["Tasks"],
    response_description="The task configuration for the requested task ID.",
    responses={
        404: {"description": "Task not found."},
    },
)
async def get_task(task_id: str, session: SessionDependency) -> TaskConfig:
    """Retrieve details and configuration for a specific task by its ID."""
    session.sync_task_statuses()
    store = session.get_tasks_store()
    if task_id not in store:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"Task with id {task_id} not found."
        )
    return store[task_id]


@router.post(
    "/bulk_create",
    status_code=status.HTTP_201_CREATED,
    summary="Bulk Create and Start Tasks",
    tags=["Tasks"],
    response_description="Success message and list of created task IDs.",
    responses={
        422: {"description": "Task validation failed prior to execution."},
        500: {"description": "Internal error occurred while starting the task process."},
    },
)
async def create_tasks(
    task_configs: list[TaskConfig], session: SessionDependency
) -> dict[str, Any]:
    """Bulk create, validate, and immediately start multiple data quality tasks.
    Validates configurations for completeness before starting processes."""
    store = session.get_tasks_store()

    task_ids = []
    details = []
    for task_config in task_configs:
        task_id = task_config.name
        try:
            if task_id in store:
                session.hotswap_task(task_config)
                details.append(f"{task_id} was hot-swapped")
            else:
                session.register_task(task_config)
                details.append(f"{task_id} was created and started")
        except Exception as e:
            traceback.print_exc()
            raise HTTPException(status_code=500, detail=str(e))

        task_ids.append(task_id)

    return {
        "message": f"Successfully processed {len(task_ids)} task requests",
        "task_ids": task_ids,
        "details": details,
    }


@router.delete(
    "/tasks/{task_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete Task",
    tags=["Tasks"],
    response_description="Task removed successfully.",
    responses={
        404: {"description": "Task not found."},
    },
)
async def delete_task(task_id: str, session: SessionDependency) -> None:
    """Terminate and delete a task by its ID.

    If the task process is running, it will be gracefully killed.
    """
    store = session.get_tasks_store()
    if task_id not in store:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"Task with id {task_id} not found."
        )

    task = session.tasks.pop(task_id, None)
    if task is not None and task._pw_process:
        gracefully_kill(task._pw_process, timeout_seconds=5)

    del store[task_id]
    metadata_store = session.get_metadata_store()
    if task_id in metadata_store:
        del metadata_store[task_id]
    contracts_store = session.get_contracts_store()
    if task_id in contracts_store:
        del contracts_store[task_id]
    session.delete_watermark_store(task_id)


@router.get(
    "/config/options",
    summary="Get Configuration Options",
    tags=["Configuration"],
    response_description="Available inputs, outputs, windows, checks, measures and policy options.",
)
async def get_config_options() -> dict[str, list[str]]:
    """Return the option names for inputs, outputs, windows, checks and schema policies."""
    return {
        "inputs": sorted(list(SOURCE_REGISTRY.keys())),
        "outputs": sorted(list(SINK_REGISTRY.keys())),
        "windows": sorted(list(WINDOW_REGISTRY.keys())),
        "instant_checks": sorted(list(INSTANT_CHECK_REGISTRY.keys())),
        "measures": sorted(list(MEASURE_REGISTRY.keys())),
        "policy_conditions": sorted(EvolvePolicy.model_fields),
        "policy_types": sorted(POLICY_TYPES),
        "policy_groups": sorted(POLICY_GROUPS),
    }

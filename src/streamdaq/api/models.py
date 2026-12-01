import time
from enum import auto
from typing import Any, Literal

from fastapi import HTTPException, status
from pydantic import (
    BaseModel,
    Field,
    field_validator,
    model_validator,
)
from strenum import LowercaseStrEnum

from streamdaq.api.adapters import validate_coerce_params
from streamdaq.checks.registry import INSTANT_CHECK_REGISTRY
from streamdaq.io.sinks.registry import SINK_REGISTRY
from streamdaq.io.sources.registry import SOURCE_REGISTRY
from streamdaq.measures.registry import MEASURE_REGISTRY
from streamdaq.schema.config import SchemaConfig
from streamdaq.schema.policies import SCHEMA_POLICY_REGISTRY
from streamdaq.temporal.windows.registry import WINDOW_REGISTRY
from streamdaq.translators.string_to_callable import resolve_must_be
from streamdaq.utils.enums import Py312EnumMeta


class InputConfig(BaseModel):
    type: str = Field(
        ..., description="The type of input source (e.g., 'markdown_table', 'kafka')."
    )
    params: dict[str, Any] = Field(
        default_factory=dict, description="Configuration parameters for the input."
    )

    @field_validator("type")
    @classmethod
    def validate_type(cls, v: str) -> str:
        if v not in SOURCE_REGISTRY:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Input type must be one of {list(SOURCE_REGISTRY.keys())}",
            )
        return v


class OutputConfig(BaseModel):
    type: str = Field(..., description="The type of output sink (e.g., 'jsonlines').")
    params: dict[str, Any] = Field(
        default_factory=dict, description="Configuration parameters for the output."
    )

    @field_validator("type")
    @classmethod
    def validate_type(cls, v: str) -> str:
        if v not in SINK_REGISTRY:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Output type must be one of {list(SINK_REGISTRY.keys())}",
            )
        return v

    # TODO: Add a model_validator to validate the params against the output class's
    # expected parameters for each output type.


class InstantCheckConfig(BaseModel):
    name: str = Field(..., description="Human-readable name for the instant check.")
    check_class: str = Field(..., description="The class name of the check (e.g., 'InRange').")
    params: dict[str, Any] = Field(
        default_factory=dict, description="Parameters for the check instance."
    )

    @field_validator("check_class")
    @classmethod
    def validate_check_class(cls, v: str) -> str:
        if v not in INSTANT_CHECK_REGISTRY:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Check class must be one of {list(INSTANT_CHECK_REGISTRY.keys())}",
            )
        return v

    @model_validator(mode="after")
    def validate_params(self) -> "InstantCheckConfig":
        check_cls = INSTANT_CHECK_REGISTRY.get(self.check_class)
        if check_cls:
            self.params = validate_coerce_params(
                check_cls,
                self.params,
                inject={"name": self.name},
                drop=("name",),
                label=self.check_class,
            )
        return self


class MeasureConfig(BaseModel):
    type: str = Field(..., description="The measure type (e.g., 'Mean', 'InRangeCount').")
    params: dict[str, Any] = Field(default_factory=dict, description="Parameters for the measure.")

    @field_validator("type")
    @classmethod
    def validate_type(cls, v: str) -> str:
        if v not in MEASURE_REGISTRY:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Measure type must be one of {list(MEASURE_REGISTRY.keys())}",
            )
        return v

    @model_validator(mode="after")
    def validate_params(self) -> "MeasureConfig":
        measure_cls = MEASURE_REGISTRY.get(self.type)
        if measure_cls:
            self.params = validate_coerce_params(measure_cls, self.params, label=self.type)
        return self


class WindowCheckConfig(BaseModel):
    name: str = Field(..., description="Human-readable name for the window check.")
    measure: MeasureConfig
    must_be: str | None = Field(
        default=None, description="Condition that the measure must satisfy (e.g., '[1, 4]', '>=2')."
    )

    @field_validator("must_be")
    @classmethod
    def validate_must_be(cls, value: str | None) -> str | None:
        if value is None:
            return value
        try:
            resolve_must_be(value)
        except ValueError as error:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(error),
            ) from error
        return value


class WindowConfig(BaseModel):
    type: str = Field(..., description="The type of window (e.g., 'sliding', 'tumbling').")
    params: dict[str, Any] = Field(default_factory=dict, description="Parameters for the window.")

    @field_validator("type")
    @classmethod
    def validate_type(cls, v: str) -> str:
        if v not in WINDOW_REGISTRY:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Window type must be one of {list(WINDOW_REGISTRY.keys())}",
            )
        return v


class WindowChecksConfig(BaseModel):
    window: WindowConfig
    checks: list[WindowCheckConfig]
    windowby_column: str
    groupby_column: str | list[str] | None = Field(
        None, description="Column, or columns, to key (group by) the stream on"
    )
    include_window_bounds: bool = Field(
        True,
        description="Whether to include window start and end columns in window checks output",
    )


class TaskStatus(LowercaseStrEnum, metaclass=Py312EnumMeta):
    """Lifecycle status of a task."""

    RUNNING = auto()
    FINISHED = auto()
    ERROR = auto()


class InactivityDetectionParams(BaseModel):
    allowed_inactivity_period_sec: int | float = Field(
        ..., gt=0, description="Longest silence (in seconds) before the stream counts as inactive."
    )
    refresh_rate_sec: int | float = Field(
        1, gt=0, description="How often (in seconds) to check the stream for inactivity."
    )
    groupby_column: str | None = Field(
        None, description="Column to detect inactivity per group of."
    )


class TaskConfig(BaseModel):
    name: str = Field(..., description="Name of the task.")
    include_streamdaq_metadata: bool = Field(
        True,
        description="Whether to include streamdaq metadata (JSON) in each result row",
    )
    append_only_input: bool = Field(
        True,
        description="Whether the input only ever adds rows. Set to false for inputs that "
        "update or delete rows.",
    )
    wait_for_late: int | None = Field(
        None,
        description="Number of time units to wait for late data before finalizing a window "
        "check result. If None, late data is ignored.",
    )
    input: InputConfig | None = Field(None, description="Input source configuration.")
    output: OutputConfig | None = Field(None, description="Output sink configuration.")
    instant_checks: list[InstantCheckConfig] = Field(default_factory=list)
    window_checks_config: WindowChecksConfig | None = None
    schema_config: SchemaConfig | None = Field(
        None, description="The expected schema and how each schema violation is handled."
    )
    status: TaskStatus = Field(default=TaskStatus.RUNNING, description="Current lifecycle status.")
    inactivity_detection_params: InactivityDetectionParams | None = None

    @field_validator("schema_config")
    @classmethod
    def validate_custom_policies(cls, v: SchemaConfig | None) -> SchemaConfig | None:
        # Custom policies are loaded with `streamdaq serve --files`, so they are known here
        unknown = sorted(v.custom_policies - set(SCHEMA_POLICY_REGISTRY)) if v else []
        if unknown:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unknown custom schema policies {unknown}. "
                f"Registered: {sorted(SCHEMA_POLICY_REGISTRY)}",
            )
        return v

    @property
    def _task_kwargs_exclude_list(self) -> list[str]:
        # Add a field here if it needs to be excluded when constructing a Task's kwargs
        return ["instant_checks", "window_checks_config", "status"]

    @property
    def _task_kwargs_mutations(self) -> dict[str, Any]:
        # Add a field here if it needs to be mutated before constructing a Task's kwargs
        kwargs_mutations: dict[str, Any] = {"output_kwargs": self.output.params}
        if self.window_checks_config:
            kwargs_mutations.update(
                windowby_column=self.window_checks_config.windowby_column,
                groupby_column=self.window_checks_config.groupby_column,
                include_window_bounds=self.window_checks_config.include_window_bounds,
            )
        if self.inactivity_detection_params:
            # Tasks expect plain dicts, whichever path builds them (register, hot-swap, restore)
            kwargs_mutations["inactivity_detection_params"] = (
                self.inactivity_detection_params.model_dump()
            )
        return kwargs_mutations

    @property
    def task_kwargs(self) -> dict[str, Any]:
        """kwargs to construct a Task instance with the values of the current config object"""
        kwargs = {**self.__dict__, **self._task_kwargs_mutations}
        for field in self._task_kwargs_exclude_list:
            kwargs.pop(field)
        return kwargs

    # https://pydantic.dev/docs/validation/dev/concepts/models/#defining-a-custom-__init__
    def model_post_init(self, context: Any) -> None:
        errors = []
        if self.input is None:
            errors.append("Input configuration is required.")
        if self.output is None:
            errors.append("Output configuration is required.")

        has_instant_checks = bool(self.instant_checks)
        has_window_checks = bool(self.window_checks_config and self.window_checks_config.checks)
        has_schema_checks = self.schema_config is not None

        if not has_instant_checks and not has_window_checks and not has_schema_checks:
            errors.append("At least one instant, window or schema check is required.")

        if errors:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=errors)


class TaskMetadata(BaseModel):
    """Runtime metadata about a task, persisted alongside its ``TaskConfig``."""

    version: int = Field(1, description="Monotonically increasing version of the task config.")
    started_at: float = Field(
        default_factory=time.time, description="System time (epoch seconds) this version started."
    )


class SessionStatus(BaseModel):
    status: Literal["running"]
    active_tasks_count: int
    version: str


class APIHeartbeat(BaseModel):
    status: Literal["OK"] = "OK"
    service: Literal["streamdaq"] = "streamdaq"

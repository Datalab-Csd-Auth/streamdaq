from typing import Literal

from pydantic import BaseModel, Field


class EverySeconds(BaseModel, extra="forbid"):
    every_seconds: int = Field(gt=0)


class Alert(BaseModel, extra="forbid"):
    """How many alerts one kind of violation produces."""

    how_many: int = Field(0, ge=0, description="Alerts before going quiet; 0 alerts every one.")
    reset: Literal["never"] | EverySeconds = Field(
        "never", description="When the count starts over."
    )


class OnViolation(BaseModel, extra="forbid"):
    alert: Alert | Literal[False] = Field(
        default_factory=Alert, description="`false` turns the alerts of this kind off."
    )


class OnViolations(BaseModel, extra="forbid"):
    """Per-violation settings, keyed `on_` and the issue kind."""

    on_missing: OnViolation = Field(default_factory=OnViolation)
    on_unexpected: OnViolation = Field(default_factory=OnViolation)
    on_type_mismatch: OnViolation = Field(default_factory=OnViolation)
    on_null_not_allowed: OnViolation = Field(default_factory=OnViolation)
    on_malformed: OnViolation = Field(default_factory=OnViolation)
    on_not_an_object: OnViolation = Field(default_factory=OnViolation)


class SchemaCheck(BaseModel, extra="forbid"):
    """Monitors the input against its declared schema, and alerts on every violation.

    The same model serves Python (``task.add_checks(SchemaCheck(...))``) and the API's
    ``schema_check`` section; ``SchemaCheck()`` turns monitoring on with the defaults.
    """

    include_raw: bool = Field(False, description="Add the nonconforming record to each alert.")
    on_violations: OnViolations = Field(default_factory=OnViolations)

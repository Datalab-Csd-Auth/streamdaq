import re
from typing import Literal, Self

from pydantic import BaseModel, Field, field_validator, model_validator

POLICY_TYPES = {"int", "float", "str", "bool", "json", "null"}
POLICY_GROUPS = {
    "numeric": {"int", "float"},
    "scalar": {"int", "float", "str", "bool"},
    "any": POLICY_TYPES,
}


class EverySeconds(BaseModel, extra="forbid"):
    every_seconds: int = Field(gt=0)


class Alert(BaseModel, extra="forbid"):
    """How many alerts one kind of violation produces."""

    how_many: int = Field(0, ge=0, description="Alerts before going quiet; 0 alerts every one.")
    # The counts live in the worker, so every reset also happens when the schema evolves
    reset: Literal["on_evolution", "never"] | EverySeconds = Field(
        "on_evolution", description="When the count starts over."
    )


class EvolvePolicy(BaseModel, extra="forbid"):
    """An evolution policy: the schema evolves if all its given conditions match."""

    field: str | None = Field(None, description="Full-match regex on the field name.")
    expected: list[str] | None = Field(None, description="The contract's type: types or groups.")
    observed: list[str] | None = Field(None, description="The type that arrived: types or groups.")

    @field_validator("field")
    @classmethod
    def _valid_regex(cls, field: str | None) -> str | None:
        if field is not None:
            try:
                re.compile(field)
            except re.error as error:
                raise ValueError(f"invalid regex {field!r}: {error}") from None
        return field

    @field_validator("expected", "observed")
    @classmethod
    def _known_types(cls, names: list[str] | None) -> list[str] | None:
        unknown = set(names or []) - POLICY_TYPES - POLICY_GROUPS.keys()
        if unknown:
            raise ValueError(
                f"unknown types {sorted(unknown)}. "
                f"Use {sorted(POLICY_TYPES)} or {sorted(POLICY_GROUPS)}."
            )
        return names

    def matches(self, field: str, expected_type: str | None, observed_type: str | None) -> bool:
        if self.field is not None and not re.fullmatch(self.field, field):
            return False
        for names, value_type in ((self.expected, expected_type), (self.observed, observed_type)):
            # A group stands for its types, e.g. "numeric" for int and float
            if names is not None and not any(
                value_type in POLICY_GROUPS.get(name, {name}) for name in names
            ):
                return False
        return True


class Evolve(BaseModel, extra="forbid"):
    """When a violation evolves the schema: after `after_n` of them, if a policy says so."""

    after_n: int = Field(ge=1, description="Violations counted before the policies are asked.")
    policies: list[EvolvePolicy] = Field(
        min_length=1, description="The schema evolves if any of them matches."
    )


class OnViolation(BaseModel, extra="forbid"):
    alert: Alert | Literal[False] = Field(
        default_factory=Alert, description="`false` turns the alerts of this kind off."
    )
    evolve: Evolve | None = Field(None, description="Absent means it only alerts.")


class OnViolations(BaseModel, extra="forbid"):
    """Per-violation settings, keyed `on_` and the issue kind."""

    on_missing: OnViolation = Field(default_factory=OnViolation)
    on_unexpected: OnViolation = Field(default_factory=OnViolation)
    on_type_mismatch: OnViolation = Field(default_factory=OnViolation)
    on_null_not_allowed: OnViolation = Field(default_factory=OnViolation)
    on_malformed: OnViolation = Field(default_factory=OnViolation)
    on_not_an_object: OnViolation = Field(default_factory=OnViolation)

    @model_validator(mode="after")
    def _evolve_fits_the_kind(self) -> Self:
        # Only a field can evolve: a null, or a message that isn't a record, can't
        for kind in ("null_not_allowed", "malformed", "not_an_object"):
            if getattr(self, f"on_{kind}").evolve is not None:
                raise ValueError(f"'on_{kind}' can't evolve the schema.")
        # A missing field has no observed type, and an unexpected one no expected type
        for kind, condition in (("missing", "observed"), ("unexpected", "expected")):
            evolve = getattr(self, f"on_{kind}").evolve
            if evolve and any(getattr(policy, condition) is not None for policy in evolve.policies):
                raise ValueError(f"A policy under 'on_{kind}' can't have '{condition}'.")
        return self


class SchemaCheck(BaseModel, extra="forbid"):
    """Monitors the input against its declared schema, and alerts on every violation.

    The same model serves Python (``task.add_checks(SchemaCheck(...))``) and the API's
    ``schema_check`` section; ``SchemaCheck()`` turns monitoring on with the defaults.
    """

    include_raw: bool = Field(False, description="Add the nonconforming record to each alert.")
    on_violations: OnViolations = Field(default_factory=OnViolations)

    def evolves(self) -> bool:
        return any(on_violation.evolve for _, on_violation in self.on_violations)

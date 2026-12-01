import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from streamdaq.schema.contract import SchemaContract

# The settings key of each violation kind: "on_" and the kind
OnViolation = Literal[
    "on_missing",
    "on_unexpected",
    "on_type_mismatch",
    "on_null_not_allowed",
    "on_malformed",
    "on_not_an_object",
    "on_evb_structure",
    "on_length_mismatch",
]
EvolvableKind = Literal["missing", "unexpected", "type_mismatch"]
EVOLVABLE_KINDS: tuple[str, ...] = ("missing", "unexpected", "type_mismatch")

RULE_TYPES: tuple[str, ...] = ("int", "float", "str", "bool", "json", "null")
TYPE_GROUPS: dict[str, tuple[str, ...]] = {
    "numeric": ("int", "float"),
    "scalar": ("int", "float", "str", "bool"),
    "any": RULE_TYPES,
}
# The rule conditions each evolvable kind accepts
_KIND_CONDITIONS: dict[str, tuple[str, ...]] = {
    "missing": ("name", "name_regex", "expected"),
    "unexpected": ("name", "name_regex", "observed"),
    "type_mismatch": ("name", "name_regex", "expected", "observed"),
}


class SniffConfig(BaseModel):
    first_n: int = Field(50, ge=1)
    timeout_seconds: int = 20


class AlertConfig(BaseModel):
    """how_many: alerts to produce before going quiet, 0 for all.
    reset: when the count starts over.
    """

    how_many: int = Field(0, ge=0)
    reset: Literal["never", "on_evolution"] | dict[Literal["every_seconds"], int] = "on_evolution"


class PolicyRule(BaseModel):
    """One evolution rule. All given conditions must match; exactly one decision is given."""

    name: str | list[str] | None = None
    name_regex: str | None = None
    expected: list[str] | None = None
    observed: list[str] | None = None
    action: Literal["evolve", "deny"] | None = None
    custom: str | None = None
    label: str | None = None

    @field_validator("name_regex")
    @classmethod
    def validate_regex(cls, name_regex: str | None) -> str | None:
        if name_regex is not None:
            try:
                re.compile(name_regex)
            except re.error as error:
                raise ValueError(f"Invalid name_regex {name_regex!r}: {error}.") from error
        return name_regex

    @field_validator("expected", "observed")
    @classmethod
    def validate_types(cls, types: list[str] | None) -> list[str] | None:
        for type_or_group in types or []:
            if type_or_group not in RULE_TYPES and type_or_group not in TYPE_GROUPS:
                raise ValueError(
                    f"Unknown type or group {type_or_group!r}. "
                    f"Allowed: {[*RULE_TYPES, *TYPE_GROUPS]}."
                )
        return types

    @model_validator(mode="after")
    def validate_rule(self) -> "PolicyRule":
        if (self.action is None) == (self.custom is None):
            raise ValueError("A policy rule needs exactly one of 'action' and 'custom'.")
        if self.name is not None and self.name_regex is not None:
            raise ValueError("A policy rule can't have both 'name' and 'name_regex'.")
        return self


class EvolutionConfig(BaseModel):
    after_n: int = Field(..., ge=1)
    policies: list[PolicyRule] = Field(..., min_length=1)


class ViolationConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    alert: AlertConfig | Literal[False] = AlertConfig()
    evolve: EvolutionConfig | None = None


class SchemaConfig(BaseModel):
    """A task's schema settings: the expected schema and how each violation is handled.

    schema: the declared schema, e.g. {"timestamp": "int", "temp": {"type": "float",
        "nullable": true}}. It replaces the input's `schema` param.
    sniff: infer the schema, or the undeclared part of it, from the first records.
    include_raw: add the nonconforming record itself to each alert.
    on_violations: per-violation alert and evolution settings, keyed "on_" and the kind (e.g.
        "on_missing"); unlisted kinds use the defaults.
    """

    # `schema` would shadow a BaseModel attribute, so the field is stored as `schema_`. Unknown
    # keys are rejected, so a misspelt or renamed setting isn't silently ignored
    model_config = ConfigDict(
        validate_by_name=True, validate_by_alias=True, serialize_by_alias=True, extra="forbid"
    )

    schema_: dict[str, str | dict[str, Any]] = Field({}, alias="schema")
    sniff: bool | SniffConfig = False
    include_raw: bool = False
    on_violations: dict[OnViolation, ViolationConfig] = {}

    @field_validator("schema_")
    @classmethod
    def validate_schema(cls, schema: dict[str, Any]) -> dict[str, Any]:
        SchemaContract.from_schema_params(schema)
        return schema

    @field_validator("on_violations")
    @classmethod
    def validate_on_violations(
        cls, on_violations: dict[str, ViolationConfig]
    ) -> dict[str, ViolationConfig]:
        for key, config in on_violations.items():
            if config.evolve is None:
                continue
            kind = key.removeprefix("on_")
            if kind not in EVOLVABLE_KINDS:
                evolvable = [f"on_{name}" for name in EVOLVABLE_KINDS]
                raise ValueError(f"'{key}' can't evolve; only {evolvable} can.")
            for rule in config.evolve.policies:
                for condition in ("name", "name_regex", "expected", "observed"):
                    if getattr(rule, condition) is not None:
                        if condition not in _KIND_CONDITIONS[kind]:
                            raise ValueError(f"Condition '{condition}' doesn't apply to '{key}'.")
        return on_violations

    @model_validator(mode="after")
    def default_sniff_config(self) -> "SchemaConfig":
        if self.sniff is True:
            self.sniff = SniffConfig()
        return self

    def violation(self, kind: str) -> ViolationConfig:
        return self.on_violations.get(f"on_{kind}", ViolationConfig())

    @property
    def evolution(self) -> dict[str, EvolutionConfig]:
        """The evolution settings of the kinds that have them, keyed by kind."""
        return {
            key.removeprefix("on_"): config.evolve
            for key, config in self.on_violations.items()
            if config.evolve is not None
        }

    @property
    def custom_policies(self) -> set[str]:
        return {
            rule.custom
            for evolution in self.evolution.values()
            for rule in evolution.policies
            if rule.custom is not None
        }

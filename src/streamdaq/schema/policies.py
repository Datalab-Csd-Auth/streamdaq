from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal

from streamdaq.schema.contract import FieldSpec

ObservedType = Literal["int", "float", "str", "bool", "json", "null"]


@dataclass(frozen=True)
class Violation:
    kind: Literal["missing", "unexpected", "type_mismatch"]
    field: str
    expected_type: str | None  # None for "unexpected"
    observed_type: ObservedType | None  # None for "missing"; "null" if only nulls were seen
    count: int  # consecutive for "missing", total otherwise
    first_seen: int  # event time, ms
    last_seen: int  # event time, ms


@dataclass(frozen=True)
class ContractView:
    """A read-only snapshot of a task's contract."""

    version: int
    fields: Mapping[str, FieldSpec]


# Returns True to evolve, False to keep the violation pending, None for no opinion
SchemaPolicy = Callable[[Violation, ContractView], bool | None]

SCHEMA_POLICY_REGISTRY: dict[str, SchemaPolicy] = {}

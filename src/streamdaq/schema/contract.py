from collections.abc import Iterable
from typing import Any, Literal

import lmdb
from pydantic import BaseModel

from streamdaq.storage.codecs.pydantic_codec import PydanticCodec
from streamdaq.storage.namespace_store import NamespaceStore

FieldType = Literal["int", "float", "str", "bool", "json"]
FIELD_TYPES: tuple[str, ...] = ("int", "float", "str", "bool", "json")

CONTRACTS_NAMESPACE = "schema_contracts"
VIOLATIONS_NAMESPACE = "schema_violations"

# Pathway's int is 64-bit
INT_MIN, INT_MAX = -(2**63), 2**63 - 1


class FieldSpec(BaseModel):
    """One field of a schema contract.

    required: must be present in every record (False: may be omitted).
    nullable: may be null (False: must always have a value).
    origin: "declared" in the schema, "sniffed" from sample records, or "evolved".
    """

    type: FieldType
    required: bool = True
    nullable: bool = False
    origin: Literal["declared", "sniffed", "evolved"] = "declared"


class SchemaContract(BaseModel):
    fields: dict[str, FieldSpec] = {}
    version: int = 1

    @classmethod
    def from_schema_params(cls, schema_params: dict[str, Any]) -> "SchemaContract":
        """Parses a declared schema, in shorthand (``"int"``) or full form."""
        fields = {}
        for name, spec in schema_params.items():
            spec = {"type": spec} if isinstance(spec, str) else dict(spec)
            if spec.get("type") not in FIELD_TYPES:
                raise ValueError(
                    f"Unknown type {spec.get('type')!r} for schema field '{name}'. "
                    f"Allowed types: {list(FIELD_TYPES)}."
                )
            fields[name] = FieldSpec(**spec, origin="declared")
        return cls(fields=fields)

    @classmethod
    def from_records(cls, records: list[dict[str, Any]]) -> "SchemaContract":
        """Infers a contract from sample records.

        A field is required only if every record has it, and nullable if any record has it null.
        Its type is the merge of the types seen; a field that is only ever null is ``json``.
        """
        types: dict[str, set[str]] = {}
        nullable: set[str] = set()
        for record in records:
            for name, value in record.items():
                types.setdefault(name, set())
                if value is None:
                    nullable.add(name)
                else:
                    types[name].add(value_type(value))
        fields = {
            name: FieldSpec(
                type=merge_types(seen) if seen else "json",
                required=all(name in record for record in records),
                nullable=name in nullable,
                origin="sniffed",
            )
            for name, seen in types.items()
        }
        return cls(fields=fields)

    def merge(self, sniffed: "SchemaContract") -> tuple["SchemaContract", list[str]]:
        """Adds the sniffed fields to the declared ones, which win. Returns the conflicts too."""
        fields = dict(sniffed.fields)
        conflicts = []
        for name, declared in self.fields.items():
            if name in sniffed.fields:
                sniffed_type = sniffed.fields[name].type
                if merge_types([declared.type, sniffed_type]) != declared.type:
                    conflicts.append(
                        f"Field '{name}' is declared as '{declared.type}' but was sniffed as "
                        f"'{sniffed_type}'; the declared type is used."
                    )
            fields[name] = declared
        return SchemaContract(fields=fields), conflicts

    def require(self, columns: Iterable[str]) -> None:
        """Marks the given columns as required. They must be in the contract."""
        for column in columns:
            if column not in self.fields:
                raise ValueError(
                    f"Column '{column}' is used by the task but is not in the schema "
                    f"(known fields: {list(self.fields)})."
                )
            self.fields[column].required = True

    def apply_changes(self, changes: Iterable[dict[str, Any]]) -> "SchemaContract":
        """The next version of the contract, with the given evolution changes applied.

        A change has the violation ``kind`` and ``field``, plus the observed ``type`` and
        ``nullable`` for ``unexpected`` and the observed ``type`` for ``type_mismatch``.
        """
        evolved = self.model_copy(deep=True)
        evolved.version += 1
        for change in changes:
            name = change["field"]
            if change["kind"] == "unexpected":
                evolved.fields[name] = FieldSpec(
                    type=change["type"],
                    required=False,
                    nullable=change["nullable"],
                    origin="evolved",
                )
            elif change["kind"] == "missing":
                del evolved.fields[name]
            elif change["kind"] == "type_mismatch":
                evolved.fields[name].type = change["type"]
                evolved.fields[name].origin = "evolved"
        return evolved


class ViolationCounter(BaseModel):
    """The evidence for evolving one kind and field, against one contract version."""

    task: str
    version: int
    kind: Literal["missing", "unexpected", "type_mismatch"]
    field: str
    count: int = 0  # consecutive for "missing", total otherwise
    observed: list[str] = []  # every type seen, "null" included
    first_seen: int
    last_seen: int
    denied: bool = False
    pending_at: int | None = None  # the count at which a custom policy kept it pending


def value_type(value: Any) -> str | None:
    """The contract type of a decoded JSON value, ``None`` for null and ``"bigint"`` for an
    integer outside Pathway's 64-bit range."""
    if value is None:
        return None
    # bool before int, because isinstance(True, int) is True
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int" if INT_MIN <= value <= INT_MAX else "bigint"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "str"
    return "json"


def merge_types(types: Iterable[str]) -> str:
    """The type that accepts all the given ones: int and float merge into float, any other
    mix (and ``bigint``, which isn't a contract type) into json."""
    merged = set(types)
    if len(merged) == 1 and merged <= set(FIELD_TYPES):
        return merged.pop()
    if merged == {"int", "float"}:
        return "float"
    return "json"


def conforms(value: Any, field_type: str) -> bool:
    if field_type == "json":
        return True
    got = value_type(value)
    return got == field_type or (field_type == "float" and got in ("int", "bigint"))


def get_contracts_store(env: lmdb.Environment) -> NamespaceStore[SchemaContract]:
    return NamespaceStore(env, CONTRACTS_NAMESPACE, PydanticCodec(SchemaContract))


def get_violations_store(env: lmdb.Environment) -> NamespaceStore[ViolationCounter]:
    return NamespaceStore(env, VIOLATIONS_NAMESPACE, PydanticCodec(ViolationCounter))

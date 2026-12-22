from typing import Any, Literal, Self

import pathway as pw
from pydantic import BaseModel, StrictBool, ValidationError

_PW_TYPES = {"int": int, "float": float, "str": str, "bool": bool, "json": pw.Json}


class SchemaField(BaseModel, frozen=True, extra="forbid"):
    """A field in a schema."""

    type: Literal["int", "float", "str", "bool", "json"]
    required: StrictBool
    nullable: StrictBool


class SchemaContract(BaseModel, frozen=True, extra="forbid"):
    """A schema contract."""

    fields: dict[str, SchemaField]
    version: int = 1

    @classmethod
    def from_params(cls, params: dict[str, Any]) -> Self:
        """A declared schema. Every field is an object with exactly `type`, `required` and
        `nullable`, so a schema has one way to be written."""
        fields = {}
        for name, spec in params.items():
            try:
                fields[name] = SchemaField.model_validate(spec)
            except ValidationError as error:
                # Named per field, so the user knows which one of the schema is wrong
                reasons = "; ".join(
                    f"{'.'.join(map(str, issue['loc'])) or 'field'}: {issue['msg']}"
                    for issue in error.errors()
                )
                raise ValueError(f"Schema field '{name}': {reasons}") from None
        return cls(fields=fields)

    def evolve(self, changes: dict[str, SchemaField | None]) -> Self:
        """The next version of the contract: each change sets a field, or drops it when None."""
        fields = dict(self.fields)
        for name, field in changes.items():
            if field is None:
                fields.pop(name, None)
            else:
                fields[name] = field
        return self.model_copy(update={"fields": fields, "version": self.version + 1})

    def _to_pw_schema(self) -> type[pw.Schema]:
        """The contract as the schema a typed connector read parses with."""
        columns = {}
        for name, field in self.fields.items():
            dtype = _PW_TYPES[field.type]
            if field.nullable or not field.required:
                dtype = dtype | None
            # An optional field that is absent reads as null
            default = {} if field.required else {"default_value": None}
            columns[name] = pw.column_definition(dtype=dtype, **default)
        return pw.schema_builder(columns)

    def _from_json(self, record: pw.ColumnExpression) -> dict[str, pw.ColumnExpression]:
        """The contract as typed columns, for records that streamdaq parsed itself.

        `_to_pw_schema` is for when Pathway parses the messages. When streamdaq parses them
        instead (a compact decoder, or schema monitoring), each record lands in one ``pw.Json``
        column, and this splits it into the same typed columns::

            table.select(**contract._from_json(pw.this.record))
        """
        columns = {}
        for name, field in self.fields.items():
            value = record.get(name)  # None when the record lacks the field
            if field.type == "int":
                value = value.as_int()
            elif field.type == "float":
                value = value.as_float()
            elif field.type == "str":
                value = value.as_str()
            elif field.type == "bool":
                value = value.as_bool()
            # A "json" field keeps its value as pw.Json

            # Same column types as `_to_pw_schema`: only a field that is always there and never
            # null drops the `| None`
            if field.required and not field.nullable:
                value = pw.unwrap(value)
            columns[name] = value
        return columns

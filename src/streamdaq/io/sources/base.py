from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import ClassVar

import pathway as pw

from streamdaq.io.sources.registry import SOURCE_REGISTRY
from streamdaq.io.utils import DTYPE_STR_TO_DTYPE, DataFormat, split_connector_params
from streamdaq.schema.config import SchemaConfig, SniffConfig
from streamdaq.schema.contract import FieldSpec, SchemaContract
from streamdaq.schema.sniffer import discover_schema, evb_records, json_records
from streamdaq.schema.validation import ViolationReporter, split
from streamdaq.utils.picklable import Lambda

RawTable = pw.Table | tuple[pw.Table, Callable[[pw.Table], pw.Table]]


def _compact_columns(schema_params: dict) -> dict[str, str]:
    """A declared compact schema as flat columns. It's either flat, like native data, or nested
    as ``{"fields": {...}, "tags": {...}}``."""
    if not (
        schema_params.keys() <= {"fields", "tags"}
        and all(isinstance(columns, dict) for columns in schema_params.values())
    ):
        return schema_params
    tags = schema_params.get("tags", {})
    if not_str := [tag for tag, dtype_str in tags.items() if dtype_str != "str"]:
        raise ValueError(f"EVB tags are text, so declare them as 'str': {not_str}.")
    return {**schema_params.get("fields", {}), **tags}


def _split_post_transform(
    raw: RawTable,
) -> tuple[pw.Table, Callable[[pw.Table], pw.Table] | None]:
    # A compact custom source returns its table together with a post-transform
    return raw if isinstance(raw, tuple) else (raw, None)


class BaseSource(ABC):
    """A streamdaq input source. With schema monitoring, and for compact data, it reads every
    message as raw JSON text and Stream DaQ turns the messages into typed columns. Native data
    without schema monitoring is read with a typed Pathway schema."""

    source_type: ClassVar[str] = ""
    supports_compact: ClassVar[bool] = True
    reserved_param_keys: ClassVar[tuple[str, ...]] = ("data_type", "schema", "timeout")

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        if cls.source_type:
            SOURCE_REGISTRY[cls.source_type] = cls

    def __init__(self, params: dict) -> None:
        self.data_type = DataFormat(params.get("data_type", DataFormat.NATIVE))
        if self.data_type == DataFormat.COMPACT and not self.supports_compact:
            raise ValueError(
                f"The '{self.source_type}' source does not support the 'compact' data format."
            )
        schema_params = params.get("schema", {})
        # Flattened here, so schema monitoring sees the same columns as the conversion
        self.schema_params = (
            _compact_columns(schema_params)
            if self.data_type == DataFormat.COMPACT
            else schema_params
        )
        self.timeout: int | None = params.get("timeout")
        self.connector_params = split_connector_params(params, self.reserved_param_keys)
        self.files_path: str | None = None

    @abstractmethod
    def read_raw(self) -> RawTable:
        """Every message as one row, with its raw JSON text in a ``data`` column. A compact custom
        source also returns a post-transform."""

    def read_typed(self, schema: type[pw.Schema]) -> pw.Table:
        """Native data as typed columns, parsed by the connector itself."""
        raise NotImplementedError(f"The '{self.source_type}' source has no typed read.")

    def typed_schema(self) -> type[pw.Schema]:
        """The declared schema as a Pathway schema; an optional or nullable field may be None."""
        if not self.schema_params:
            raise ValueError(
                f"The '{self.source_type}' source needs a 'schema' when schema monitoring is off."
            )
        columns = {}
        for name, spec in SchemaContract.from_schema_params(self.schema_params).fields.items():
            dtype = DTYPE_STR_TO_DTYPE[spec.type]
            if spec.required and not spec.nullable:
                columns[name] = pw.column_definition(dtype=dtype)
            else:
                columns[name] = pw.column_definition(dtype=dtype | None, default_value=None)
        return pw.schema_builder(columns)

    def __call__(self, **kwargs) -> pw.Table:
        if self.data_type == DataFormat.NATIVE:
            return self.read_typed(self.typed_schema())
        return self.read_parsed()

    def read_parsed(self) -> pw.Table:
        """The raw messages, parsed by Stream DaQ against the declared or sniffed contract."""
        # Read before sniffing, so a factory error is raised here rather than in the sniffer
        raw = self.read_raw()
        # Without schema monitoring, extra fields are left out and nonconforming records dropped
        valid, _, _ = self.parse(
            raw,
            self.contract(),
            SchemaConfig(),
            time_column=None,
            reporter=None,
            ignore_unexpected=True,
        )
        return valid

    def contract(self) -> SchemaContract:
        """The declared schema, or the one sniffed from the first message."""
        if self.schema_params:
            contract = SchemaContract.from_schema_params(self.schema_params)
        else:
            timeout = {"timeout_seconds": self.timeout} if self.timeout is not None else {}
            contract = self.sniff(SniffConfig(first_n=1, **timeout))
        return self.with_time(contract)

    def with_time(self, contract: SchemaContract) -> SchemaContract:
        # Compact data always carries its event time in the 'time' field
        if self.data_type == DataFormat.COMPACT and "time" not in contract.fields:
            contract.fields["time"] = FieldSpec(type="int")
        return contract

    def parse(
        self,
        raw: RawTable,
        contract: SchemaContract,
        schema_config: SchemaConfig,
        *,
        time_column: str | None,
        reporter: ViolationReporter | None,
        ignore_unexpected: bool = False,
    ) -> tuple[pw.Table, pw.Table, pw.Table]:
        """Splits the raw messages into the valid rows, as typed columns, and the alert bodies.
        Also returns the checked table, which carries every record."""
        table, post_transform = _split_post_transform(raw)
        valid, alert_bodies, checked = split(
            table,
            contract,
            schema_config,
            evb=self.data_type == DataFormat.COMPACT,
            time_column=time_column,
            reporter=reporter,
            ignore_unexpected=ignore_unexpected,
        )
        if post_transform is not None:
            valid = post_transform(valid)
        return valid, alert_bodies, checked

    def sniff(self, config: SniffConfig) -> SchemaContract:
        is_compact = self.data_type == DataFormat.COMPACT
        return discover_schema(
            get_table_function=Lambda(lambda: _split_post_transform(self.read_raw())[0]),
            to_records=evb_records if is_compact else json_records,
            first_n=config.first_n,
            timeout_seconds=config.timeout_seconds,
            files_path=self.files_path,
        )

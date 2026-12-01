from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import ClassVar

import pathway as pw

from streamdaq.io.sources.registry import SOURCE_REGISTRY
from streamdaq.io.utils import DTYPE_STR_TO_DTYPE, DataFormat, split_connector_params
from streamdaq.schema.evb import EVBSchema, discover_native_evb_schema
from streamdaq.schema.evb.wrangling import convert_raw_evb_to_native_format
from streamdaq.utils.picklable import Lambda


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
    raw: pw.Table | tuple[pw.Table, Callable[[pw.Table], pw.Table]],
) -> tuple[pw.Table, Callable[[pw.Table], pw.Table] | None]:
    # A compact custom source returns its table together with a post-transform
    return raw if isinstance(raw, tuple) else (raw, None)


class BaseSource(ABC):
    """A streamdaq input source that produces a native ``pw.Table``."""

    source_type: ClassVar[str] = ""
    supports_compact: ClassVar[bool] = True
    reserved_param_keys: ClassVar[tuple[str, ...]] = ("data_type", "schema", "timeout")

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        if cls.source_type:
            SOURCE_REGISTRY[cls.source_type] = cls

    def __init__(self, params: dict) -> None:
        self.data_type = DataFormat(params.get("data_type", DataFormat.NATIVE))
        self.schema_params = params.get("schema", {})
        self.timeout: int | None = params.get("timeout")
        self.connector_params = split_connector_params(params, self.reserved_param_keys)
        self.files_path: str | None = None

    @abstractmethod
    def read_raw(
        self, schema=None, data_format=None
    ) -> pw.Table | tuple[pw.Table, Callable[[pw.Table], pw.Table]]:
        """The source's table; a compact custom source also returns a post-transform."""

    def __call__(self, **kwargs) -> pw.Table:
        if self.data_type == DataFormat.NATIVE:
            return self._read_native()
        return self._read_compact()

    def _read_native(self) -> pw.Table:
        columns = {
            column: pw.column_definition(dtype=DTYPE_STR_TO_DTYPE[dtype_str])
            for column, dtype_str in self.schema_params.items()
        }
        schema = pw.schema_builder(columns) if columns else None
        return self.read_raw(schema=schema, data_format=self._native_data_format())

    def _read_compact(self) -> pw.Table:
        if not self.supports_compact:
            raise ValueError(
                f"The '{self.source_type}' source does not support the 'compact' data format."
            )

        data_format = self._compact_data_format()
        # Read before sniffing, so a factory error is raised here rather than in the sniffer
        raw_table, post_transform = _split_post_transform(
            self.read_raw(schema=EVBSchema, data_format=data_format)
        )
        if self.schema_params:
            # Fields and tags are both read by name, so they share the "fields" entry
            native_evb_schema = {
                "fields": tuple(
                    (column, DTYPE_STR_TO_DTYPE[dtype_str])
                    for column, dtype_str in _compact_columns(self.schema_params).items()
                ),
                "tags": (),
            }
        else:
            # Unset, the sniffer's own default applies
            timeout = {"timeout_seconds": self.timeout} if self.timeout is not None else {}
            native_evb_schema = discover_native_evb_schema(
                get_table_function=Lambda(
                    lambda: _split_post_transform(
                        self.read_raw(schema=EVBSchema, data_format=data_format)
                    )[0]
                ),
                files_path=self.files_path,
                **timeout,
            )

        native_table = convert_raw_evb_to_native_format(raw_table, native_evb_schema)
        return post_transform(native_table) if post_transform else native_table

    def _native_data_format(self) -> str | None:
        return None

    def _compact_data_format(self) -> str | None:
        return None

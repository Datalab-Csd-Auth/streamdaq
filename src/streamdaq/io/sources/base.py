import logging
from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import ClassVar

import pathway as pw

from streamdaq.io.decoders import DECODER_REGISTRY
from streamdaq.io.sources.registry import SOURCE_REGISTRY
from streamdaq.io.utils import DataFormat, split_connector_params
from streamdaq.schema.base import SchemaContract

logger = logging.getLogger(__name__)


class BaseSource(ABC):
    """A streamdaq input source that produces a native ``pw.Table``."""

    source_type: ClassVar[str] = ""
    reserved_param_keys: ClassVar[tuple[str, ...]] = ("data_type", "schema", "decoder")

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        if cls.source_type:
            SOURCE_REGISTRY[cls.source_type] = cls

    def __init__(self, params: dict) -> None:
        self.data_type = DataFormat(params.get("data_type", DataFormat.NATIVE))
        schema = params.get("schema") or None
        # A dict is parsed here, so an invalid schema is rejected when the task is created
        self.contract = SchemaContract.from_params(schema) if isinstance(schema, dict) else schema
        self.decoder = self._resolve_decoder(params.get("decoder"))
        self.connector_params = split_connector_params(params, self.reserved_param_keys)
        self.files_path: str | None = None

    @abstractmethod
    def read_typed(self, schema: type[pw.Schema] | None = None) -> pw.Table:
        """The connector's records, parsed by Pathway with ``schema``."""

    def read_untyped(self) -> pw.Table:
        """Each message as one row, with a single ``data`` column."""
        raise ValueError(f"The '{self.source_type}' source can't read raw messages.")

    def __call__(self, **kwargs) -> pw.Table:
        if self.data_type == DataFormat.NATIVE:
            return self.read_typed(self.contract._to_pw_schema() if self.contract else None)
        return self._read_compact()

    def _resolve_decoder(self, name: str | None) -> Callable[[str | bytes], list[dict]] | None:
        if self.data_type == DataFormat.NATIVE:
            return None
        # Checked here, so a compact input that can't be decoded fails when the task is created
        if name not in DECODER_REGISTRY:
            raise ValueError(
                f"A compact input needs a 'decoder', one of {sorted(DECODER_REGISTRY)}, "
                f"got {name!r}."
            )
        if self.contract is None:
            raise ValueError("A compact input needs a 'schema'.")
        return DECODER_REGISTRY[name]

    def _read_compact(self) -> pw.Table:
        decoder = self.decoder

        def decode(data: str | bytes) -> list[pw.Json]:
            try:
                return [pw.Json(record) for record in decoder(data)]
            except Exception as error:
                # One message the decoder can't read is dropped, so it doesn't stop the stream
                logger.warning("Dropped a message the decoder could not read: %r", error)
                return []

        # One message can hold many records, so each becomes its own row
        records = (
            self.read_untyped()
            .select(_record=pw.apply_with_type(decode, list[pw.Json], pw.this.data))
            .flatten(pw.this._record)
        )
        return records.select(**self.contract._from_json(pw.this._record))

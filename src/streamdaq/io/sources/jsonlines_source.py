from typing import ClassVar

import pathway as pw

from streamdaq.io.sources.base import BaseSource


class JsonlinesSource(BaseSource):
    source_type: ClassVar[str] = "jsonlines"
    reserved_param_keys: ClassVar[tuple[str, ...]] = (*BaseSource.reserved_param_keys, "mode")

    def __init__(self, params: dict) -> None:
        super().__init__(params)
        self.mode = params.get("mode", "streaming")

    def read_typed(self, schema: type[pw.Schema] | None = None) -> pw.Table:
        return pw.io.jsonlines.read(schema=schema, mode=self.mode, **self.connector_params)

    def read_untyped(self) -> pw.Table:
        return pw.io.plaintext.read(mode=self.mode, **self.connector_params)

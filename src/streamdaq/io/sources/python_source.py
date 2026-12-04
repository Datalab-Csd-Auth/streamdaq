import importlib
import json
from typing import ClassVar

import pathway as pw

from streamdaq.io.sources.base import BaseSource
from streamdaq.io.utils import DataFormat
from streamdaq.schema.evb import EVBSchema


def _evb_message_json(measurements: tuple[pw.Json, ...]) -> str:
    return json.dumps({"measurements": [measurement.value for measurement in measurements]})


class PythonConnectorSource(BaseSource):
    """A Python connector emits typed rows rather than JSON messages. Native rows are used as
    they are read, so schema monitoring is not available for them; compact (EVB) messages are
    turned back into JSON text and parsed like any other source."""

    source_type: ClassVar[str] = "python_connector"
    reserved_param_keys: ClassVar[tuple[str, ...]] = (
        "data_type",
        "schema",
        "timeout",
        "module",
        "class_name",
    )

    def __init__(self, params: dict) -> None:
        super().__init__(params)
        self.module = params["module"]
        self.class_name = params["class_name"]

    def read_raw(self) -> pw.Table:
        if self.data_type == DataFormat.NATIVE:
            return self.read_typed(self.typed_schema())
        table = pw.io.python.read(self._subject(), schema=EVBSchema)
        return table.select(data=pw.apply_with_type(_evb_message_json, str, pw.this.measurements))

    def read_typed(self, schema: type[pw.Schema]) -> pw.Table:
        return pw.io.python.read(self._subject(), schema=schema)

    def _subject(self) -> pw.io.python.ConnectorSubject:
        subject_class = getattr(importlib.import_module(self.module), self.class_name)
        return subject_class(**self.connector_params)

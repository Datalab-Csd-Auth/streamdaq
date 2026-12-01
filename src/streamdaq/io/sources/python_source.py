import importlib
import json
from typing import ClassVar

import pathway as pw

from streamdaq.io.sources.base import BaseSource
from streamdaq.io.utils import DTYPE_STR_TO_DTYPE, DataFormat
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
        module = importlib.import_module(self.module)
        subject_class = getattr(module, self.class_name)
        subject = subject_class(**self.connector_params)
        if self.data_type == DataFormat.COMPACT:
            table = pw.io.python.read(subject, schema=EVBSchema)
            return table.select(
                data=pw.apply_with_type(_evb_message_json, str, pw.this.measurements)
            )
        columns = {
            column: pw.column_definition(dtype=DTYPE_STR_TO_DTYPE[dtype_str])
            for column, dtype_str in self.schema_params.items()
        }
        if columns:
            return pw.io.python.read(subject, schema=pw.schema_builder(columns))
        return pw.io.python.read(subject)

    def __call__(self, **kwargs) -> pw.Table:
        if self.data_type == DataFormat.COMPACT:
            return super().__call__(**kwargs)
        return self.read_raw()

import importlib
from typing import ClassVar

import pathway as pw

from streamdaq.io.sources.base import BaseSource


class PythonConnectorSource(BaseSource):
    source_type: ClassVar[str] = "python_connector"
    reserved_param_keys: ClassVar[tuple[str, ...]] = (
        *BaseSource.reserved_param_keys,
        "module",
        "class_name",
    )

    def __init__(self, params: dict) -> None:
        super().__init__(params)
        self.module = params["module"]
        self.class_name = params["class_name"]

    def read_typed(self, schema: type[pw.Schema] | None = None) -> pw.Table:
        subject_class = getattr(importlib.import_module(self.module), self.class_name)
        return pw.io.python.read(subject_class(**self.connector_params), schema=schema)

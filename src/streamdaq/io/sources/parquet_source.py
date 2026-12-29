from typing import ClassVar

import pandas as pd
import pathway as pw

from streamdaq.io.sources.base import BaseSource


class ParquetSource(BaseSource):
    source_type: ClassVar[str] = "parquet"
    reserved_param_keys: ClassVar[tuple[str, ...]] = (*BaseSource.reserved_param_keys, "path")

    def __init__(self, params: dict) -> None:
        super().__init__(params)
        self.path = params["path"]

    def read_typed(self, schema: type[pw.Schema] | None = None) -> pw.Table:
        if schema is None:
            return pw.debug.table_from_pandas(pd.read_parquet(self.path))
        # Pathway rejects a dataframe with columns the schema doesn't name
        frame = pd.read_parquet(self.path, columns=schema.column_names())
        return pw.debug.table_from_pandas(frame, schema=schema)

from typing import ClassVar

import pandas as pd
import pathway as pw

from streamdaq.io.sources.base import BaseSource


class ParquetSource(BaseSource):
    """Parquet holds typed columns rather than JSON messages, so the table is used as it is read,
    and schema monitoring is not available."""

    source_type: ClassVar[str] = "parquet"
    supports_compact: ClassVar[bool] = False
    reserved_param_keys: ClassVar[tuple[str, ...]] = ("data_type", "schema", "path")

    def __init__(self, params: dict) -> None:
        super().__init__(params)
        self.path = params["path"]

    def read_raw(self) -> pw.Table:
        return pw.debug.table_from_pandas(pd.read_parquet(self.path))

    def __call__(self, **kwargs) -> pw.Table:
        return self.read_raw()

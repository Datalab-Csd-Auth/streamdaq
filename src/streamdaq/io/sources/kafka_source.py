import uuid
from typing import ClassVar

import pathway as pw

from streamdaq.io.sources.base import BaseSource


class KafkaSource(BaseSource):
    source_type: ClassVar[str] = "kafka"

    def read_typed(self, schema: type[pw.Schema] | None = None) -> pw.Table:
        # The contract describes JSON fields, so a typed read is always JSON
        return pw.io.kafka.read(**{**self._params(), "format": "json"}, schema=schema)

    def read_untyped(self) -> pw.Table:
        return pw.io.kafka.read(**{**self._params(), "format": "raw"})

    def _params(self) -> dict:
        params = dict(self.connector_params)
        # Pathway reads the consumer group from the rdkafka settings only
        rdkafka_settings = dict(params.get("rdkafka_settings", {}))
        rdkafka_settings.setdefault("group.id", f"streamdaq_reader_{uuid.uuid4().hex[:8]}")
        params["rdkafka_settings"] = rdkafka_settings
        return params

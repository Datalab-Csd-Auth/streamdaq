from typing import ClassVar

import pathway as pw

from streamdaq.io.sources.base import BaseSource
from streamdaq.io.utils import ensure_unique_mqtt_client_id


class MqttSource(BaseSource):
    source_type: ClassVar[str] = "mqtt"

    def read_typed(self, schema: type[pw.Schema] | None = None) -> pw.Table:
        # The contract describes JSON fields, so a typed read is always JSON
        return pw.io.mqtt.read(**{**self._params(), "format": "json"}, schema=schema)

    def read_untyped(self) -> pw.Table:
        return pw.io.mqtt.read(**{**self._params(), "format": "raw"})

    def _params(self) -> dict:
        params = dict(self.connector_params)
        params["uri"] = ensure_unique_mqtt_client_id(params.get("uri", ""), role="reader")
        return params

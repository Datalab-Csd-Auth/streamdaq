from typing import ClassVar

import pathway as pw

from streamdaq.io.sources.base import BaseSource
from streamdaq.io.utils import ensure_unique_mqtt_client_id


class MqttSource(BaseSource):
    source_type: ClassVar[str] = "mqtt"

    def read_raw(self) -> pw.Table:
        return self._read(format="raw")

    def read_typed(self, schema: type[pw.Schema]) -> pw.Table:
        return self._read(format="json", schema=schema)

    def _read(self, **format_params) -> pw.Table:
        params = {**self.connector_params, **format_params}
        params["uri"] = ensure_unique_mqtt_client_id(params.get("uri", ""), role="reader")
        return pw.io.mqtt.read(**params)

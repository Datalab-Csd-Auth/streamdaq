from typing import ClassVar

import pathway as pw

from streamdaq.io.sources.base import BaseSource
from streamdaq.io.utils import ensure_unique_mqtt_client_id


class MqttSource(BaseSource):
    source_type: ClassVar[str] = "mqtt"

    def read_raw(self) -> pw.Table:
        params = dict(self.connector_params)
        params["format"] = "raw"
        params["uri"] = ensure_unique_mqtt_client_id(params.get("uri", ""), role="reader")
        return pw.io.mqtt.read(**params)

from collections.abc import Callable
from typing import Any, ClassVar

import pathway as pw

from streamdaq.io.sources.base import BaseSource, RawTable
from streamdaq.io.utils import DataFormat


class CustomSource(BaseSource):
    """A user-defined source registered via the ``@source`` decorator.

    ``read_raw`` is supplied by the user factory rather than a built-in connector. It returns
    the raw messages, one per row in a ``data`` column; a compact factory returns them in a
    ``(raw_table, post_transform)`` tuple, and streamdaq applies ``post_transform`` to the
    typed rows.
    """

    reserved_param_keys: ClassVar[tuple[str, ...]] = (
        *BaseSource.reserved_param_keys,
        "data_format",
    )

    def __init__(self, factory: Callable[..., Any], params: dict) -> None:
        super().__init__(params)
        self.factory = factory

    def read_raw(self) -> RawTable:
        result = self.factory(**self.connector_params)
        if self.data_type == DataFormat.NATIVE:
            if not isinstance(result, pw.Table):
                raise TypeError(
                    f"A native custom source must return a `pw.Table`, got {type(result).__name__}."
                )
            table = result
        elif isinstance(result, tuple) and len(result) == 2 and callable(result[1]):
            table = result[0]
        else:
            raise TypeError(
                "A compact custom source must return a `(pw.Table, post_transform)` tuple."
            )
        if "data" not in table.column_names():
            raise TypeError(
                "A custom source must return the raw messages in a `data` column, e.g. "
                '`pw.io.mqtt.read(..., format="raw")`; streamdaq parses them itself. '
                f"Got columns {table.column_names()}."
            )
        return result

    def __call__(self, **kwargs) -> pw.Table:
        # The factory returns raw messages, so even native data is parsed by Stream DaQ
        return self.read_parsed()


def build_custom_input(factory: Callable[..., Any], data_format: str) -> Callable[[dict], Any]:
    """Builds the param-taking source factory that the engine invokes for a custom source."""

    def build(params: dict[str, Any]) -> CustomSource:
        # The decorator fixes what the factory returns, so its format wins over the params
        return CustomSource(factory, {**params, "data_type": data_format})

    return build

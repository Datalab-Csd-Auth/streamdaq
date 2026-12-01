from collections.abc import Callable
from typing import Any, ClassVar

import pathway as pw

from streamdaq.io.sources.base import BaseSource
from streamdaq.io.utils import DataFormat


class CustomSource(BaseSource):
    """A user-defined source registered via the ``@source`` decorator.

    ``read_raw`` is supplied by the user factory rather than a built-in connector: a native
    factory returns a ``pw.Table``; a compact factory returns a ``(raw_table, post_transform)``
    tuple, which streamdaq sniffs, converts to native form and post-transforms.
    """

    reserved_param_keys: ClassVar[tuple[str, ...]] = (
        *BaseSource.reserved_param_keys,
        "data_format",
    )

    def __init__(self, factory: Callable[..., Any], params: dict) -> None:
        super().__init__(params)
        self.factory = factory

    def read_raw(
        self, schema=None, data_format=None
    ) -> pw.Table | tuple[pw.Table, Callable[[pw.Table], pw.Table]]:
        result = self.factory(**self.connector_params)
        if self.data_type == DataFormat.NATIVE:
            if not isinstance(result, pw.Table):
                raise TypeError(
                    f"A native custom source must return a `pw.Table`, got {type(result).__name__}."
                )
        elif not (isinstance(result, tuple) and len(result) == 2 and callable(result[1])):
            raise TypeError(
                "A compact custom source must return a `(pw.Table, post_transform)` tuple."
            )
        return result


def build_custom_input(factory: Callable[..., Any], data_format: str) -> Callable[[dict], Any]:
    """Builds the param-taking source factory that the engine invokes for a custom source."""

    def build(params: dict[str, Any]) -> CustomSource:
        # The decorator fixes what the factory returns, so its format wins over the params
        return CustomSource(factory, {**params, "data_type": data_format})

    return build

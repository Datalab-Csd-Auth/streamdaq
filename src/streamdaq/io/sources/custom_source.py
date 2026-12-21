from collections.abc import Callable
from typing import Any, ClassVar

import pathway as pw

from streamdaq.io.sources.base import BaseSource


class CustomSource(BaseSource):
    """A user-defined source registered via the ``@source`` decorator.

    The user factory replaces a built-in connector and returns a ``pw.Table``: a native one
    returns the typed rows; a compact one returns a ``data`` column, which streamdaq decodes
    with the input's ``decoder``.
    """

    reserved_param_keys: ClassVar[tuple[str, ...]] = (
        *BaseSource.reserved_param_keys,
        "data_format",
    )

    def __init__(self, factory: Callable[..., Any], params: dict) -> None:
        super().__init__(params)
        self.factory = factory

    def read_typed(self, schema: type[pw.Schema] | None = None) -> pw.Table:
        return self._read()

    def read_untyped(self) -> pw.Table:
        return self._read()

    def _read(self) -> pw.Table:
        result = self.factory(**self.connector_params)
        if not isinstance(result, pw.Table):
            raise TypeError(
                f"A custom source must return a `pw.Table`, got {type(result).__name__}."
            )
        return result


def build_custom_input(factory: Callable[..., Any], data_format: str) -> Callable[[dict], Any]:
    """Builds the param-taking source factory that the engine invokes for a custom source."""

    def build(params: dict[str, Any]) -> CustomSource:
        # The decorator fixes what the factory returns, so its format wins over the params
        return CustomSource(factory, {**params, "data_type": data_format})

    return build

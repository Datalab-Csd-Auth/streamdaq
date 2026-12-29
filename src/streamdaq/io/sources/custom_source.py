from collections.abc import Callable
from typing import Any

import pathway as pw

from streamdaq.io.sources.base import BaseSource
from streamdaq.schema.validate import decode_native


class CustomSource(BaseSource):
    """A user-defined source registered via ``@source()``: the factory returns typed rows."""

    def __init__(self, factory: Callable[..., Any], params: dict, name: str) -> None:
        # Set on the instance, before the params are checked, so errors name the source; on the
        # class it would register `CustomSource` itself as an input type
        self.source_type = name
        super().__init__(params)
        self.factory = factory

    def read_typed(self, schema: type[pw.Schema] | None = None) -> pw.Table:
        return self._read()

    def _read(self) -> pw.Table:
        result = self.factory(**self.connector_params)
        if not isinstance(result, pw.Table):
            raise TypeError(
                f"A custom source must return a `pw.Table`, got {type(result).__name__}."
            )
        return result


class UntypedCustomSource(CustomSource):
    """A user-defined source registered via ``@source(parse=True)``: the factory returns the
    incoming messages in a ``data`` column, so streamdaq can infer, parse and monitor them.
    """

    def read_untyped(self) -> pw.Table:
        return self._read()

    def read_typed(self, schema: type[pw.Schema] | None = None) -> pw.Table:
        # Pathway can't parse a table that already exists, so each message is parsed here
        if self.contract is None:
            raise ValueError("An untyped custom source needs a 'schema', or its schema inferred.")
        return self._read_decoded(_decode_native)


def _decode_native(data: str | bytes) -> list[dict]:
    record, found = decode_native(data)
    if record is None:
        raise ValueError(found[0]["kind"])
    return [record]


def build_custom_input(
    factory: Callable[..., Any], parse: bool, name: str
) -> Callable[[dict], Any]:
    """Builds the param-taking source factory that the engine invokes for a custom source."""
    source_class = UntypedCustomSource if parse else CustomSource

    def build(params: dict[str, Any]) -> CustomSource:
        return source_class(factory, params, name)

    return build

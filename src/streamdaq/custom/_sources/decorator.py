from collections.abc import Callable
from typing import Any

from streamdaq.io.sources.custom_source import build_custom_input
from streamdaq.io.sources.registry import SOURCE_REGISTRY
from streamdaq.utils.picklable import Lambda


def source(name: str | None = None, parse: bool = False):
    """Registers the decorated factory as a custom streamdaq input source.
    It can then be referenced by name as an input ``type`` in a task payload.
    The payload's ``connector_params`` are forwarded to the decorated factory as
    keyword arguments.

    ``parse``: ``False`` if the factory returns a table with its columns. ``True`` if it returns
    the incoming data as text, one message per row in a ``data`` column, and streamdaq parses it:
    it can then infer the schema, monitor it, and unpack compact data (``data_type`` and
    ``decoder`` in the payload)."""

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        source_name = name or func.__name__
        SOURCE_REGISTRY[source_name] = build_custom_input(Lambda(func), parse, source_name)
        return func

    return decorator

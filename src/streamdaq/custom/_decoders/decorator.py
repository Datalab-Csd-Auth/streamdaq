from collections.abc import Callable
from typing import Any

from streamdaq.io.decoders import DECODER_REGISTRY
from streamdaq.utils.picklable import Lambda


def decoder(name: str | None = None):
    """Registers the decorated function as a decoder of compact messages.
    It can then be referenced by name as an input's ``decoder``. It takes one raw message
    (``str`` or ``bytes``) and returns its records as a list of dicts."""

    def decorator(
        func: Callable[[str | bytes], list[dict[str, Any]]],
    ) -> Callable[[str | bytes], list[dict[str, Any]]]:
        DECODER_REGISTRY[name or func.__name__] = Lambda(func)
        return func

    return decorator

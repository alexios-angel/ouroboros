"""A synchronous publish and subscribe bus between analysis and views."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from typing import Any

Handler = Callable[..., Any]

INSTRUCTION_DECODED = "instruction_decoded"
FUNCTION_CREATED = "function_created"
SYMBOL_RENAMED = "symbol_renamed"


class EventBus:
    """Calls every handler of a topic, in subscription order, before returning."""

    __slots__ = ("_handlers",)

    def __init__(self) -> None:
        self._handlers: defaultdict[str, list[Handler]] = defaultdict(list)

    def subscribe(self, topic: str, handler: Handler) -> None:
        self._handlers[topic].append(handler)

    def unsubscribe(self, topic: str, handler: Handler) -> None:
        self._handlers[topic].remove(handler)

    def publish(self, topic: str, /, *args: Any, **kwargs: Any) -> None:
        for handler in tuple(self._handlers.get(topic, ())):
            handler(*args, **kwargs)

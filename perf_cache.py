"""Bounded TTL caching and same-loop request coalescing for async reads."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Hashable
from threading import Lock
from time import monotonic
from typing import Generic, TypeVar

T = TypeVar("T")


class AsyncCache(Generic[T]):
    def __init__(self, *, ttl: float, maxsize: int):
        if ttl < 0 or maxsize < 1:
            raise ValueError("Cache TTL must be nonnegative and maxsize must be positive.")
        self._ttl = ttl
        self._maxsize = maxsize
        self._entries: OrderedDict[Hashable, tuple[float, T]] = OrderedDict()
        self._flights: dict[tuple[asyncio.AbstractEventLoop, Hashable], asyncio.Task[T]] = {}
        self._lock = Lock()

    async def get(
        self, key: Hashable, load: Callable[[], Awaitable[T]], *,
        cache_if: Callable[[T], bool] | None = None,
    ) -> T:
        """Return a warm value or shield a shared load from individual waiter cancellation."""
        loop = asyncio.get_running_loop()
        flight = (loop, key)
        with self._lock:
            hit = self._entries.get(key)
            if hit is not None:
                expires, value = hit
                if monotonic() < expires:
                    self._entries.move_to_end(key)
                    return value
                del self._entries[key]
            task = self._flights.get(flight)
            if task is None:
                task = asyncio.Task(self._load(flight, load, cache_if), loop=loop)
                self._flights[flight] = task
                task.add_done_callback(self._consume_exception)
        return await asyncio.shield(task)

    async def _load(self, flight, load, cache_if) -> T:
        task = asyncio.current_task()
        try:
            value = await load()
            if self._ttl and (cache_if is None or cache_if(value)):
                with self._lock:
                    if self._flights.get(flight) is task:
                        key = flight[1]
                        self._entries[key] = (monotonic() + self._ttl, value)
                        self._entries.move_to_end(key)
                        if len(self._entries) > self._maxsize:
                            self._entries.popitem(last=False)
            return value
        finally:
            with self._lock:
                if self._flights.get(flight) is task:
                    del self._flights[flight]

    @staticmethod
    def _consume_exception(task: asyncio.Task) -> None:
        if not task.cancelled():
            task.exception()

    def invalidate(self, key: Hashable) -> None:
        with self._lock:
            self._entries.pop(key, None)
            for flight in tuple(self._flights):
                if flight[1] == key:
                    del self._flights[flight]

    def invalidate_prefix(self, prefix: str | tuple) -> None:
        """Evict keys with a matching string or tuple prefix, including in-flight loads."""
        def matches(key):
            return isinstance(key, type(prefix)) and key[:len(prefix)] == prefix

        with self._lock:
            for key in tuple(self._entries):
                if matches(key):
                    del self._entries[key]
            for flight in tuple(self._flights):
                if matches(flight[1]):
                    del self._flights[flight]

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._flights.clear()

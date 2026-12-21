"""Bridge blocking SDK iterators without putting StopIteration in asyncio Futures."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Iterator
from threading import Lock
from typing import Generic, TypeVar, cast

T = TypeVar("T")


def _next_item(iterator: Iterator[T]) -> tuple[bool, T | None]:
    try:
        return True, next(iterator)
    except StopIteration:
        return False, None


def _close(iterator: Iterator[T]) -> None:
    close = getattr(iterator, "close", None)
    if callable(close):
        close()


class _BlockingStream(Generic[T]):
    def __init__(self, factory: Callable[[], Iterator[T]]) -> None:
        self._factory = factory
        self._iterator: Iterator[T] | None = None
        self._lock = Lock()
        self._busy = False
        self._closed = False

    def step(self) -> tuple[bool, T | None]:
        with self._lock:
            if self._closed:
                return False, None
            iterator = self._iterator
            self._busy = True
        try:
            if iterator is None:
                iterator = self._factory()
            with self._lock:
                if self._closed:
                    return False, None
            return _next_item(iterator)
        finally:
            with self._lock:
                closed = self._closed
                self._iterator = None if closed else iterator
                self._busy = False
            # The async caller cannot interrupt a blocking SDK operation.
            # On cancellation, this worker still owns its iterator.
            if closed and iterator is not None:
                _close(iterator)

    def take_for_close(self) -> Iterator[T] | None:
        with self._lock:
            self._closed = True
            if self._busy:
                return None
            iterator, self._iterator = self._iterator, None
            return iterator


async def async_from_sync(factory: Callable[[], Iterator[T]]) -> AsyncIterator[T]:
    stream = _BlockingStream(factory)
    try:
        while True:
            available, value = await asyncio.to_thread(stream.step)
            if not available:
                return
            yield cast(T, value)
    finally:
        iterator = stream.take_for_close()
        if iterator is not None:
            await asyncio.to_thread(_close, iterator)

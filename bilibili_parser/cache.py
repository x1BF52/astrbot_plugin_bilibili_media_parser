"""Generic bounded async TTL cache with in-flight request deduplication."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Generic, TypeVar

T = TypeVar("T")


class AsyncTTLCache(Generic[T]):
    """In-memory bounded TTL cache that coalesces concurrent misses per key."""

    def __init__(self, *, max_size: int = 512) -> None:
        self._max_size = max(int(max_size), 1)
        # Entry layout: (written_at, expires_at, value)
        self._entries: dict[str, tuple[float, float, T]] = {}
        self._inflight: dict[str, asyncio.Task[T]] = {}
        self._lock = asyncio.Lock()

    def __len__(self) -> int:
        return len(self._entries)

    async def get_or_fetch(
        self,
        key: str,
        ttl: float,
        fetcher: Callable[[], Awaitable[T]],
        *,
        copy_fn: Callable[[T], T] | None = None,
        should_cache: Callable[[T], bool] | None = None,
    ) -> T:
        now = time.monotonic()
        async with self._lock:
            cached = self._entries.get(key)
            if cached is not None and ttl > 0 and cached[1] > now:
                return copy_fn(cached[2]) if copy_fn is not None else cached[2]
            task = self._inflight.get(key)
            if task is None:
                task = asyncio.create_task(fetcher())
                self._inflight[key] = task

        succeeded = False
        result: T | None = None
        try:
            result = await task
            succeeded = True
        finally:
            if task.done():
                async with self._lock:
                    if self._inflight.get(key) is task:
                        self._inflight.pop(key, None)
                    cacheable = (
                        succeeded
                        and ttl > 0
                        and result is not None
                        and (should_cache(result) if should_cache is not None else True)
                    )
                    if cacheable:
                        written_at = time.monotonic()
                        stored = copy_fn(result) if copy_fn is not None else result
                        self._entries[key] = (written_at, written_at + ttl, stored)
                        self._prune(written_at)

        assert result is not None
        return copy_fn(result) if copy_fn is not None else result

    def _prune(self, now: float) -> None:
        self._entries = {
            cache_key: entry
            for cache_key, entry in self._entries.items()
            if entry[1] > now
        }
        while len(self._entries) > self._max_size:
            oldest_key = min(
                self._entries,
                key=lambda cache_key: self._entries[cache_key][0],
            )
            self._entries.pop(oldest_key, None)

    def clear(self) -> None:
        self._entries.clear()

    async def cancel_all(self) -> None:
        tasks = list(self._inflight.values())
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._inflight.clear()
        self._entries.clear()

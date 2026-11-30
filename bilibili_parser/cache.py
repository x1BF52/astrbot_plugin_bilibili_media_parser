"""Generic bounded async TTL cache with in-flight request deduplication."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Generic, TypeVar

T = TypeVar("T")


class AsyncTTLCache(Generic[T]):
    """In-memory bounded TTL cache that coalesces concurrent misses per key."""

    def __init__(
        self,
        *,
        max_size: int = 512,
        is_valid: Callable[[T], bool] | None = None,
        on_evict: Callable[[T], None] | None = None,
    ) -> None:
        self._max_size = max(int(max_size), 1)
        self._is_valid = is_valid
        self._on_evict = on_evict
        # Entry layout: (written_at, expires_at, value); dict order tracks write recency.
        self._entries: dict[str, tuple[float, float, T]] = {}
        self._inflight: dict[str, asyncio.Task[T]] = {}
        self._lock = asyncio.Lock()

    def __len__(self) -> int:
        return len(self._entries)

    def _evict_value(self, value: T) -> None:
        if self._on_evict is not None:
            self._on_evict(value)

    def _valid_entry(self, key: str, now: float) -> T | None:
        cached = self._entries.get(key)
        if cached is None:
            return None
        if cached[1] <= now or (
            self._is_valid is not None and not self._is_valid(cached[2])
        ):
            self._entries.pop(key, None)
            self._evict_value(cached[2])
            return None
        return cached[2]

    def peek(
        self,
        key: str,
        *,
        copy_fn: Callable[[T], T] | None = None,
    ) -> T | None:
        """Return a valid cached value without starting a fetch, or None on miss."""
        value = self._valid_entry(key, time.monotonic())
        if value is None:
            return None
        return copy_fn(value) if copy_fn is not None else value

    def put(self, key: str, value: T, ttl: float) -> None:
        """Insert or overwrite one cache entry directly."""
        if ttl <= 0:
            return
        now = time.monotonic()
        previous = self._entries.pop(key, None)
        if previous is not None and previous[2] != value:
            self._evict_value(previous[2])
        self._entries[key] = (now, now + ttl, value)
        self._prune(now)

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
            if ttl > 0:
                cached = self._valid_entry(key, now)
                if cached is not None:
                    return copy_fn(cached) if copy_fn is not None else cached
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
                        stored = copy_fn(result) if copy_fn is not None else result
                        self.put(key, stored, ttl)

        assert result is not None
        return copy_fn(result) if copy_fn is not None else result

    def _prune(self, now: float) -> None:
        if len(self._entries) <= self._max_size:
            return
        kept: dict[str, tuple[float, float, T]] = {}
        for cache_key, entry in self._entries.items():
            if entry[1] > now:
                kept[cache_key] = entry
            else:
                self._evict_value(entry[2])
        self._entries = kept
        while len(self._entries) > self._max_size:
            oldest_key = next(iter(self._entries))
            evicted = self._entries.pop(oldest_key)
            self._evict_value(evicted[2])

    def clear(self) -> None:
        for entry in self._entries.values():
            self._evict_value(entry[2])
        self._entries.clear()

    async def cancel_all(self) -> None:
        tasks = list(self._inflight.values())
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._inflight.clear()
        self.clear()

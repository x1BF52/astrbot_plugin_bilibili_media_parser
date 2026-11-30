import asyncio
import unittest

from bilibili_parser.cache import AsyncTTLCache
from bilibili_parser.wbi import extract_wbi_key, mixin_key_from_urls, sign_wbi_params


class WbiSigningTests(unittest.TestCase):
    def test_extract_and_derive_mixin_key(self):
        img_url = "https://i0.hdslb.com/bfs/wbi/7cd084941338484aae1ad9425b84077c.png"
        sub_url = "https://i0.hdslb.com/bfs/wbi/4932caff0ff746eab6f01bf08b70ac45.png"
        self.assertEqual(extract_wbi_key(img_url), "7cd084941338484aae1ad9425b84077c")
        mixin = mixin_key_from_urls(img_url, sub_url)
        self.assertEqual(mixin, "ea1db124af3c7062474693fa704f4ff8")

    def test_sign_wbi_params_filters_forbidden_chars_and_adds_signature(self):
        mixin = "ea1db124af3c7062474693fa704f4ff8"
        signed = sign_wbi_params(
            {"foo": "114", "bar": "514!", "baz": "1919810"},
            mixin,
            now=1702204169,
        )
        self.assertEqual(signed["bar"], "514")
        self.assertEqual(signed["wts"], "1702204169")
        self.assertEqual(len(signed["w_rid"]), 32)
        self.assertTrue(all(c in "0123456789abcdef" for c in signed["w_rid"]))


class AsyncTTLCacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_coalesces_concurrent_inflight_fetches(self):
        cache: AsyncTTLCache[dict[str, int]] = AsyncTTLCache(max_size=4)
        calls = 0
        gate = asyncio.Event()

        async def fetcher():
            nonlocal calls
            calls += 1
            await gate.wait()
            return {"value": calls}

        tasks = [
            asyncio.create_task(
                cache.get_or_fetch("k1", 60, fetcher, copy_fn=dict)
            )
            for _ in range(5)
        ]
        await asyncio.sleep(0)
        gate.set()
        results = await asyncio.gather(*tasks)

        self.assertEqual(calls, 1)
        self.assertEqual(results, [{"value": 1}] * 5)
        # Mutating returned copy must not pollute cached copy.
        results[0]["value"] = 999
        again = await cache.get_or_fetch("k1", 60, fetcher, copy_fn=dict)
        self.assertEqual(again, {"value": 1})
        self.assertEqual(calls, 1)

    async def test_evicts_oldest_when_max_size_exceeded(self):
        cache: AsyncTTLCache[int] = AsyncTTLCache(max_size=2)
        for idx in range(3):
            async def fetch(val=idx):
                return val

            await cache.get_or_fetch(f"k{idx}", 60, fetch)
        self.assertEqual(len(cache), 2)
        self.assertIsNone(cache.peek("k0"))
        self.assertEqual(cache.peek("k1"), 1)
        self.assertEqual(cache.peek("k2"), 2)

    async def test_cancel_all_cancels_inflight_and_clears(self):
        cache: AsyncTTLCache[int] = AsyncTTLCache()
        started = asyncio.Event()

        async def slow_fetch():
            started.set()
            await asyncio.sleep(60)
            return 1

        task = asyncio.create_task(cache.get_or_fetch("slow", 60, slow_fetch))
        await started.wait()
        await cache.cancel_all()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(len(cache), 0)

    async def test_on_evict_and_is_valid_callbacks(self):
        evicted: list[str] = []
        valid_values = {"a", "b", "c"}
        cache: AsyncTTLCache[str] = AsyncTTLCache(
            max_size=2,
            is_valid=lambda v: v in valid_values,
            on_evict=evicted.append,
        )
        cache.put("k1", "a", 60)
        cache.put("k2", "b", 60)
        # Adding a 3rd entry evicts "a"
        cache.put("k3", "c", 60)
        self.assertEqual(evicted, ["a"])

        # Invalidating "b" causes peek to miss and evict "b"
        valid_values.remove("b")
        self.assertIsNone(cache.peek("k2"))
        self.assertEqual(evicted, ["a", "b"])

        cache.clear()
        self.assertEqual(evicted, ["a", "b", "c"])


if __name__ == "__main__":
    unittest.main()

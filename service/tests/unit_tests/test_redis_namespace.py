# coding: utf-8
"""A Redis namespace is literal even when a key pattern contains wildcards."""

import fakeredis.aioredis
import pytest

from openjiuwen_runtime.service import RedisCacheBackend
from openjiuwen_runtime.service.context.primitives.kv_store import KVStore


@pytest.mark.unit
@pytest.mark.parametrize("prefix", ["svc[1]", "svc?", "svc*", r"svc\1", ""])
async def test_scan_preserves_literal_prefix_and_user_pattern(prefix):
    async with fakeredis.aioredis.FakeRedis() as client:
        store = KVStore(client, prefix=prefix)
        await store.set("item:a", "1")
        await store.set("item:bc", "2")
        await KVStore(client, prefix="svc1").set("item:z", "3")

        assert await store.scan("item:?") == ["item:a"]


@pytest.mark.unit
async def test_clear_namespace_matches_literal_brackets():
    async with fakeredis.aioredis.FakeRedis() as client:
        cache = RedisCacheBackend(client, prefix="svc[1]")
        other = RedisCacheBackend(client, prefix="svc1")
        await cache.set("key", "one")
        await other.set("key", "two")

        assert await cache.clear_namespace() == 1
        assert await cache.get("key") is None
        assert await other.get("key") == "two"

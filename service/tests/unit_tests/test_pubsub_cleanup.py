# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""A failed SUBSCRIBE must return its connection to the pool."""
import asyncio

import fakeredis.aioredis
import pytest

from openjiuwen_runtime.service.context.primitives.pubsub import PubSub


@pytest.mark.unit
@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError])
async def test_interrupted_subscribe_releases_connection(monkeypatch, error):
    client = fakeredis.aioredis.FakeRedis(max_connections=1)
    connection = client.connection_pool.connection_class
    send = connection.send_command

    async def interrupt(self, command, *args, **kwargs):
        if command == "SUBSCRIBE":
            raise error("interrupted")
        return await send(self, command, *args, **kwargs)

    monkeypatch.setattr(connection, "send_command", interrupt)
    try:
        with pytest.raises(error, match="interrupted"):
            async for _ in PubSub(client).subscribe("events"):
                pytest.fail("unexpected message after interrupted subscribe")
        # A leaked subscription would exhaust this one-connection pool.
        assert await client.ping()
    finally:
        await client.aclose()

# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""A message that could not be handled must be rejected, never silently acked."""

import asyncio
import json
from unittest import TestCase
from unittest.mock import patch

from openjiuwen_runtime.foundation.messaging import amqp_json


class _Message:
    def __init__(self, body, routing_key="demo.key"):
        self.body = body
        self.routing_key = routing_key
        self.acked = False
        self.rejected = False
        self.requeue = None

    async def ack(self):
        self.acked = True

    async def reject(self, requeue=True):
        self.rejected = True
        self.requeue = requeue


class _Iterator:
    def __init__(self, messages):
        self._messages = messages

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False

    def __aiter__(self):
        return self._drain()

    async def _drain(self):
        for message in self._messages:
            yield message


class _Queue:
    def __init__(self, messages):
        self._messages = messages

    async def bind(self, exchange, routing_key):
        return None

    def iterator(self):
        return _Iterator(self._messages)


class _Channel:
    def __init__(self, queue):
        self._queue = queue
        self.prefetch = None

    async def set_qos(self, prefetch_count):
        self.prefetch = prefetch_count

    async def declare_exchange(self, name, exchange_type, durable):
        return object()

    async def declare_queue(self, name, durable, auto_delete):
        return self._queue


class _Connection:
    def __init__(self, queue):
        self._channel = _Channel(queue)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False

    async def channel(self):
        return self._channel


class _AioPika:
    class ExchangeType:
        TOPIC = "topic"

    def __init__(self, connection):
        self._connection = connection

    def connect_robust(self, url):
        return _ready(self._connection)


async def _ready(value):
    return value


def _consume(messages, handler):
    connection = _Connection(_Queue(messages))
    with patch(
        "openjiuwen_runtime.foundation.messaging.amqp_json._require_aio_pika",
        return_value=_AioPika(connection),
    ):
        asyncio.run(
            amqp_json.consume_topic_json_forever(
                amqp_url="amqp://guest:guest@127.0.0.1/",
                exchange_name="topic-demo",
                routing_key_pattern="demo.#",
                queue_name="demo",
                prefetch_count=10,
                handler=handler,
            )
        )


class TestConsumerAckBehaviour(TestCase):

    def test_successful_handler_acks(self):
        message = _Message(json.dumps({"k": 1}).encode())

        async def handler(body, routing_key):
            return None

        _consume([message], handler)

        self.assertTrue(message.acked)
        self.assertFalse(message.rejected)

    def test_handler_failure_rejects_and_keeps_consuming(self):
        failing = _Message(json.dumps({"k": 1}).encode())
        following = _Message(json.dumps({"k": 2}).encode())
        seen = []

        async def handler(body, routing_key):
            seen.append(body["k"])
            if body["k"] == 1:
                raise RuntimeError("downstream down")

        _consume([failing, following], handler)

        self.assertTrue(failing.rejected)
        self.assertFalse(failing.acked)
        self.assertFalse(failing.requeue)
        self.assertEqual(seen, [1, 2])
        self.assertTrue(following.acked)

    def test_bad_json_rejects(self):
        message = _Message(b"not-json")

        async def handler(body, routing_key):
            raise AssertionError("handler must not run")

        _consume([message], handler)

        self.assertTrue(message.rejected)
        self.assertFalse(message.acked)

    def test_non_object_body_rejects(self):
        message = _Message(json.dumps([1, 2]).encode())

        async def handler(body, routing_key):
            raise AssertionError("handler must not run")

        _consume([message], handler)

        self.assertTrue(message.rejected)
        self.assertFalse(message.acked)

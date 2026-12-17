# coding: utf-8
"""Ask the node-local Agent Memory issuer to prepare a tenant before dispatch."""

from __future__ import annotations

import asyncio
import json
import logging
import os

logger = logging.getLogger("agent_runtime.session_manager")


async def ensure_memory_key(group_id: str, bot_id: str, user_id: str) -> None:
    """Keep memory optional. Only the issuer and AgentServer see a plaintext key."""
    path = os.getenv("JIUWEN_MEMORY_ISSUER_SOCKET")
    if not path:
        return
    try:
        async with asyncio.timeout(3):
            reader, writer = await asyncio.open_unix_connection(path)
            try:
                writer.write(json.dumps([group_id, bot_id, user_id]).encode() + b"\n")
                await writer.drain()
                if await reader.readexactly(3) != b"ok\n":
                    raise OSError("unexpected issuer response")
            finally:
                writer.close()
                await writer.wait_closed()
    except (OSError, asyncio.IncompleteReadError):
        logger.warning("Agent Memory tenant key unavailable, continuing session routing")

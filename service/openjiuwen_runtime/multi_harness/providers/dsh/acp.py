"""DSH-private ACP JSON-RPC transport.

One reader owns stdout. Control responses are never blocked by display replay.
Cancellation of a caller does not cancel the runtime request implicitly.
"""
from __future__ import annotations

import asyncio
import json
from collections import deque
from typing import Any, Awaitable, Callable, Mapping, Sequence


class AcpError(Exception):
    def __init__(self, error: Mapping[str, Any]):
        self.code = error.get('code')
        self.data = error.get('data')
        super().__init__(str(error.get('message', 'ACP request failed')))


class AcpClient:
    """Private client; normal turn cancellation uses ``session/cancel``.

    Shutdown closes stdin and waits for EOF; no terminate/kill fallback. A
    shutdown timeout remains observable and keeps the process reference.
    """

    def __init__(self) -> None:
        self.proc: asyncio.subprocess.Process | None = None
        self.notifications: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.stderr: deque[str] = deque(maxlen=40)
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._next_id = 0
        self._write_lock = asyncio.Lock()
        self._reader: asyncio.Task[None] | None = None
        self._stderr_reader: asyncio.Task[None] | None = None
        self._handlers: set[asyncio.Task[None]] = set()
        self._request_handler: Callable[[dict[str, Any]], Awaitable[Any]] | None = None
        self.failure: Exception | None = None

    async def start(
        self, argv: Sequence[str], *, cwd: str, env: Mapping[str, str],
        on_request: Callable[[dict[str, Any]], Awaitable[Any]] | None = None,
    ) -> None:
        if self.proc is not None:
            raise RuntimeError('ACP client already started')
        self._request_handler = on_request
        self.proc = await asyncio.create_subprocess_exec(
            *argv, cwd=cwd, env=dict(env), stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            limit=32 * 1024 * 1024,
        )
        self._reader = asyncio.create_task(self._read())
        self._stderr_reader = asyncio.create_task(self._read_stderr())

    async def send(self, frame: Mapping[str, Any]) -> None:
        async with self._write_lock:
            proc = self.proc
            if self.failure is not None:
                raise self.failure
            if proc is None or proc.stdin is None or proc.stdin.is_closing():
                raise ConnectionError('DSH ACP stdin is closed')
            proc.stdin.write((json.dumps({'jsonrpc': '2.0', **frame},
                                         ensure_ascii=False) + '\n').encode())
            await proc.stdin.drain()

    async def request(self, method: str, params: Mapping[str, Any],
                      *, timeout: float | None = 30,
                      sent: asyncio.Event | None = None) -> Any:
        self._next_id += 1
        request_id = self._next_id
        future = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        try:
            await self.send({'id': request_id, 'method': method, 'params': params})
            if sent is not None:
                sent.set()
            async with asyncio.timeout(timeout):
                return await asyncio.shield(future)
        finally:
            if sent is not None:
                sent.set()
            self._pending.pop(request_id, None)
            if not future.done():
                future.cancel()
            elif not future.cancelled():
                future.exception()

    async def cancel(self, session_id: str) -> None:
        await self.send({'method': 'session/cancel', 'params': {'sessionId': session_id}})

    async def _serve_request(self, frame: dict[str, Any]) -> None:
        try:
            if self._request_handler is None:
                await self.send({'id': frame['id'], 'error': {
                    'code': -32601, 'message': 'Unsupported client request'}})
            else:
                result = await self._request_handler(frame)
                await self.send({'id': frame['id'], 'result': result})
        except asyncio.CancelledError:
            raise
        except AcpError as exc:
            try:
                await self.send({'id': frame['id'], 'error': {
                    'code': exc.code, 'message': str(exc)}})
            except Exception:
                pass
        except Exception:
            try:
                await self.send({'id': frame['id'], 'error': {
                    'code': -32603, 'message': 'Client request failed'}})
            except Exception:
                pass

    async def _read(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        try:
            async for line in self.proc.stdout:
                frame = json.loads(line)
                if not isinstance(frame, dict):
                    raise ValueError('ACP frame must be an object')
                if 'method' in frame:
                    if 'id' in frame:
                        task = asyncio.create_task(self._serve_request(frame))
                        self._handlers.add(task)
                        task.add_done_callback(self._handlers.discard)
                    else:
                        self.notifications.put_nowait(frame)
                else:
                    future = self._pending.get(frame.get('id'))
                    if future is not None and not future.done():
                        if 'error' in frame:
                            future.set_exception(AcpError(frame['error']))
                        else:
                            future.set_result(frame.get('result'))
            self.failure = ConnectionError('DSH ACP stdout closed')
        except Exception as exc:
            self.failure = exc
        finally:
            error = self.failure or ConnectionError('DSH ACP reader stopped')
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(error)
            for task in list(self._handlers):
                task.cancel()

    async def _read_stderr(self) -> None:
        assert self.proc is not None and self.proc.stderr is not None
        while chunk := await self.proc.stderr.read(4096):
            self.stderr.append(chunk.decode(errors='replace'))

    async def close(self, *, timeout: float = 15) -> None:
        proc = self.proc
        if proc is None:
            return
        if proc.stdin is not None:
            proc.stdin.close()
        await asyncio.wait_for(proc.wait(), timeout)
        tasks = [t for t in (self._reader, self._stderr_reader, *self._handlers)
                 if t is not None]
        await asyncio.gather(*tasks, return_exceptions=True)
        self.proc = None

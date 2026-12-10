"""NDJSON 子进程传输：行分帧的双向 JSON 通道。

外挂 CLI 型大厨的共同形态——宿主起一个子进程，双方按行交换 JSON。本模块把这件事
做对一次，适配器只管帧的语义。

四个容易写错、且每家都会撞上的点：

1. **大行**。带 base64 图片的帧可以到几十 MB。默认行上限给够（32 MiB），并在超限时
   给出明确错误，而不是静默截断成一个解析不了的半行。
2. **stderr 必须读，但不能无界攒着**。不读会在管道缓冲填满后把子进程卡死；全攒着
   会在长会话里吃掉内存。这里起一个常驻任务读 stderr，只保留尾部若干行。
3. **退出要分阶段**。先关 stdin（让子进程自己收尾），等一会儿，再 terminate，最后
   kill。直接 kill 会丢掉子进程本来要吐的终态帧。
4. **stderr 可能带凭据**。子进程的环境变量里有 token，报错信息里可能回显。本模块
   只负责把尾巴给出来，**调用方外发给用户前必须脱敏**。
"""

from __future__ import annotations

import asyncio
import json
from collections import deque
from typing import Any, AsyncIterator, Mapping, Sequence

from ..contract.errors import ProtocolError, ProviderError

__all__ = ["NdjsonProcess", "DEFAULT_MAX_LINE_BYTES"]

#: 单行上限。SDK 常见的 1 MiB 默认值会被一张 base64 截图撑爆，所以给到 32 MiB。
DEFAULT_MAX_LINE_BYTES = 32 * 1024 * 1024

#: stderr 尾部保留的行数。
_STDERR_TAIL_LINES = 40


class NdjsonProcess:
    """一个按行交换 JSON 的子进程。

    Args:
        argv: 完整命令行。
        cwd: 工作目录。
        env: 环境变量；为 ``None`` 时继承当前进程。**可能含凭据，不要记日志。**
        max_line_bytes: 单行上限。
    """

    def __init__(
        self,
        argv: Sequence[str],
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        max_line_bytes: int = DEFAULT_MAX_LINE_BYTES,
    ) -> None:
        if not argv:
            raise ValueError("argv must not be empty")
        self._argv = tuple(argv)
        self._cwd = cwd
        self._env = dict(env) if env is not None else None
        self._max_line_bytes = max_line_bytes
        self._proc: asyncio.subprocess.Process | None = None
        self._stderr_tail: deque[str] = deque(maxlen=_STDERR_TAIL_LINES)
        self._stderr_task: asyncio.Task[None] | None = None

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self._proc is not None else None

    @property
    def returncode(self) -> int | None:
        return self._proc.returncode if self._proc is not None else None

    @property
    def alive(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    def stderr_tail(self) -> str:
        """最近若干行 stderr。**外发前必须脱敏。**"""
        return "".join(self._stderr_tail)

    async def start(self) -> None:
        """拉起子进程。"""
        if self._proc is not None:
            raise ProtocolError("ndjson process already started")
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *self._argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=self._cwd,
                env=self._env,
                limit=self._max_line_bytes,
            )
        except FileNotFoundError as exc:
            raise ProviderError(
                f"executable not found: {self._argv[0]}", category="invalid_request"
            ) from exc
        except OSError as exc:
            raise ProviderError(f"failed to spawn {self._argv[0]}: {exc}", category="network") from exc

        self._stderr_task = asyncio.create_task(self._drain_stderr())

    async def send(self, frame: Mapping[str, Any]) -> None:
        """写一帧。"""
        proc = self._require_proc()
        if proc.stdin is None or proc.stdin.is_closing():
            raise ProviderError("child stdin is closed", category="provider_crash")
        payload = (json.dumps(frame, ensure_ascii=False) + "\n").encode("utf-8")
        try:
            proc.stdin.write(payload)
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError) as exc:
            raise ProviderError(
                f"child died while writing: {exc}", category="provider_crash"
            ) from exc

    async def frames(self) -> AsyncIterator[dict[str, Any]]:
        """逐帧读取，直到 stdout 关闭。

        非 JSON 的行**不会**让整条流失败——某些 CLI 会往 stdout 混入非结构化输出。
        这类行被跳过，由调用方通过 :meth:`stderr_tail` 排查。
        """
        proc = self._require_proc()
        assert proc.stdout is not None
        while True:
            try:
                line = await proc.stdout.readline()
            except ValueError as exc:
                # readline 在超过 limit 时抛 ValueError。
                raise ProviderError(
                    f"child emitted a line over {self._max_line_bytes} bytes", category="provider_crash"
                ) from exc
            if not line:
                return
            text = line.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            try:
                frame = json.loads(text)
            except json.JSONDecodeError:
                continue
            if isinstance(frame, dict):
                yield frame

    async def close(self, *, grace_seconds: float = 5.0) -> None:
        """分阶段退出：关 stdin → 等 → terminate → kill。幂等。"""
        proc = self._proc
        if proc is None:
            return

        if proc.returncode is None and proc.stdin is not None and not proc.stdin.is_closing():
            try:
                proc.stdin.close()
            except (BrokenPipeError, ConnectionResetError):
                pass

        if proc.returncode is None:
            try:
                await asyncio.wait_for(proc.wait(), timeout=grace_seconds)
            except asyncio.TimeoutError:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=grace_seconds)
                except asyncio.TimeoutError:
                    proc.kill()
                    await proc.wait()

        if self._stderr_task is not None:
            self._stderr_task.cancel()
            try:
                await self._stderr_task
            except asyncio.CancelledError:
                pass
            self._stderr_task = None

    async def settle(self, timeout: float = 2.0) -> int | None:
        """等子进程退出并把 stderr 读完，返回退出码。

        stdout 关闭不代表 stderr 也读完了，而"进程为什么退出"往往写在 stderr 的最后
        几行。读到流结束就立刻去看 stderr 尾巴，可能拿不到真正的原因。

        Returns:
            退出码；``timeout`` 内没退出则返回 ``None``。
        """
        proc = self._proc
        if proc is None:
            return None
        try:
            await asyncio.wait_for(proc.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            return None
        task = self._stderr_task
        if task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
            except asyncio.TimeoutError:
                pass
        return proc.returncode

    def _require_proc(self) -> asyncio.subprocess.Process:
        if self._proc is None:
            raise ProtocolError("ndjson process not started")
        return self._proc

    async def _drain_stderr(self) -> None:
        """常驻读 stderr，只留尾部。不读会在管道满时把子进程卡死。"""
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        try:
            while True:
                line = await proc.stderr.readline()
                if not line:
                    return
                self._stderr_tail.append(line.decode("utf-8", errors="replace"))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - 诊断通道不应影响主流程
            return

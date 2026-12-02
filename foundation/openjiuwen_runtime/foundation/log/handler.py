# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

import atexit
import gzip
import logging
import os
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# 后台单线程跟不上时，宁可丢掉待压缩的轮转片段，也不在事件循环里等待。
_MAX_PENDING_ROTATING = 4


class CompressedRotatingFileHandler(RotatingFileHandler):
    """
    支持压缩的日志轮转 Handler

    当日志文件达到指定大小时，自动轮转并压缩旧日志文件。
    压缩后的文件以 .gz 格式保存，保留最近 backupCount 个压缩文件。
    """

    # 压缩是纯 CPU/IO 工作，且必须串行，避免轮转时竞争归档序号。
    _pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="log-gzip")
    _inflight_lock = threading.Lock()
    _inflight: set[str] = set()

    def __init__(
            self,
            filename: str,
            mode: str = "a",
            maxBytes: int = 0,
            backupCount: int = 0,
            encoding: Optional[str] = None,
            delay: bool = False,
    ):
        self._ensure_log_dir(filename)
        super().__init__(
            filename, mode=mode, maxBytes=maxBytes, backupCount=backupCount, encoding=encoding, delay=delay
        )

    def _ensure_log_dir(self, filename: str) -> None:
        log_dir = os.path.dirname(filename)
        if log_dir and not os.path.exists(log_dir):
            os.makedirs(log_dir, exist_ok=True)

    def doRollover(self) -> None:
        """
        执行日志轮转

        1. 关闭当前日志文件
        2. 立即重命名并重新打开写入流
        3. 压缩和清理归档交给后台单线程

        主线程只做 O(1) rename + reopen，gzip（compresslevel=1）在后台完成，
        不再阻塞 asyncio 事件循环。
        """
        if self.stream:
            self.stream.close()
            self.stream = None

        log_path = Path(self.baseFilename)
        log_name = log_path.name
        log_dir = log_path.parent
        self._sweep_orphans(log_dir, log_name)
        tmp_path = log_path.with_name(
            f"{log_name}.{os.getpid()}.{time.time_ns()}.rotating"
        )
        if log_path.exists():
            os.replace(log_path, tmp_path)

        # 先恢复写入，后续日志不会丢；压缩在后台完成。
        self.stream = self._open()

        if not tmp_path.exists():
            return
        failed_path = log_dir / f"{log_name}.failed"
        if not self._reserve_pending(tmp_path):
            self._keep_failed_rotation(tmp_path, failed_path)
            logger.warning(
                "kept rotated log %s; gzip backlog is full", failed_path
            )
            return
        try:
            self._pool.submit(self._compress_async, tmp_path, log_name, self.backupCount)
        except RuntimeError:
            self._release_pending(tmp_path)
            self._keep_failed_rotation(tmp_path, failed_path)
            logger.warning("kept rotated log %s; gzip worker is shut down", failed_path)

    def _compress_async(self, tmp_path: Path, log_name: str, keep: int) -> None:
        """后台压缩一个轮转文件并清理旧归档。"""
        log_dir = tmp_path.parent
        try:
            if keep > 0:
                compressed_files = sorted(
                    log_dir.glob(f"{log_name}.*.gz"),
                    key=lambda p: p.stat().st_mtime if p.exists() else 0,
                )
                while len(compressed_files) >= keep:
                    oldest = compressed_files.pop(0)
                    oldest.unlink(missing_ok=True)
                for i in range(keep - 1, 0, -1):
                    src = log_dir / f"{log_name}.{i}.gz"
                    if src.exists():
                        src.replace(log_dir / f"{log_name}.{i + 1}.gz")

            out_path = log_dir / f"{log_name}.1.gz"
            partial = log_dir / f"{log_name}.{os.getpid()}.1.gz.partial"
            self._track(partial)
            try:
                with open(tmp_path, "rb") as f_in:
                    with gzip.open(partial, "wb", compresslevel=1) as f_out:
                        shutil.copyfileobj(f_in, f_out, 1024 * 1024)
                partial.replace(out_path)
            finally:
                self._release(partial)
        except Exception:  # noqa: BLE001 - 压缩失败不能杀死后台线程
            logger.warning("failed to compress rotated log %s", tmp_path, exc_info=True)
            self._unlink_or_warn(log_dir / f"{log_name}.{os.getpid()}.1.gz.partial")
            self._keep_failed_rotation(tmp_path, log_dir / f"{log_name}.failed")
        else:
            self._unlink_or_warn(tmp_path)
        finally:
            self._release_pending(tmp_path)

    def _keep_failed_rotation(self, tmp_path: Path, failed_path: Path) -> None:
        """压缩失败时只留最近一份原文，覆盖更旧的失败副本。"""
        try:
            tmp_path.replace(failed_path)
        except OSError:
            logger.warning("failed to retain rotated log %s", tmp_path, exc_info=True)

    def _sweep_orphans(self, log_dir: Path, log_name: str) -> None:
        """删掉本进程留下、且当前没有在压缩的临时文件。失败副本另留。

        判断和删除都在锁内完成。删除失败放到锁外再打日志，避免 warning
        再次进入轮转时去拿同一把锁。不探测其他 pid 是否存活：Windows 上
        os.kill(pid, 0) 会终止目标进程。其他进程的临时文件留在原地。
        """
        failed: list[tuple[Path, OSError]] = []
        with self._inflight_lock:
            for path in list(log_dir.glob(f"{log_name}.*.rotating")):
                if str(path) in self._inflight or not self._should_reap(path, log_name, ".rotating"):
                    continue
                error = self._try_unlink(path)
                if error is not None:
                    failed.append((path, error))
            for path in list(log_dir.glob(f"{log_name}.*.partial")):
                if str(path) in self._inflight or not self._should_reap(path, log_name, ".partial"):
                    continue
                error = self._try_unlink(path)
                if error is not None:
                    failed.append((path, error))
        for path, error in failed:
            logger.warning("failed to remove rotated log %s", path, exc_info=error)

    @staticmethod
    def _should_reap(path: Path, log_name: str, suffix: str) -> bool:
        pid = _pid_from_temp_name(path.name, log_name, suffix)
        return pid == os.getpid()

    def _reserve_pending(self, tmp_path: Path) -> bool:
        key = str(tmp_path)
        with self._inflight_lock:
            if len(self._inflight) >= _MAX_PENDING_ROTATING:
                return False
            self._inflight.add(key)
            return True

    def _track(self, path: Path) -> None:
        with self._inflight_lock:
            self._inflight.add(str(path))

    def _release(self, path: Path) -> None:
        with self._inflight_lock:
            self._inflight.discard(str(path))

    def _release_pending(self, tmp_path: Path) -> None:
        self._release(tmp_path)

    @staticmethod
    def _try_unlink(path: Path) -> Optional[OSError]:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            return exc
        return None

    def _unlink_or_warn(self, path: Path) -> None:
        error = self._try_unlink(path)
        if error is not None:
            logger.warning("failed to remove rotated log %s", path, exc_info=error)


def _pid_from_temp_name(name: str, log_name: str, suffix: str) -> Optional[int]:
    prefix = log_name + "."
    if not (name.startswith(prefix) and name.endswith(suffix)):
        return None
    pid_text = name[len(prefix):-len(suffix)].split(".", 1)[0]
    if not pid_text.isdigit():
        return None
    return int(pid_text)


def _shutdown_log_gzip_pool() -> None:
    CompressedRotatingFileHandler._pool.shutdown(wait=False, cancel_futures=True)


atexit.register(_shutdown_log_gzip_pool)

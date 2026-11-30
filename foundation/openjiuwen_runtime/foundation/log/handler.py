# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

import gzip
import logging
import os
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


class CompressedRotatingFileHandler(RotatingFileHandler):
    """
    支持压缩的日志轮转 Handler

    当日志文件达到指定大小时，自动轮转并压缩旧日志文件。
    压缩后的文件以 .gz 格式保存，保留最近 backupCount 个压缩文件。
    """

    # 压缩是纯 CPU/IO 工作，且必须串行，避免轮转时竞争归档序号。
    _pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="log-gzip")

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
        tmp_path = log_path.with_name(
            f"{log_name}.{os.getpid()}.{time.time_ns()}.rotating"
        )
        if log_path.exists():
            os.replace(log_path, tmp_path)

        # 先恢复写入，后续日志不会丢；压缩在后台完成。
        self.stream = self._open()

        if tmp_path.exists():
            self._pool.submit(self._compress_async, tmp_path, log_name, self.backupCount)

    def _compress_async(self, tmp_path: Path, log_name: str, keep: int) -> None:
        """后台压缩一个轮转文件并清理旧归档。"""
        try:
            log_dir = tmp_path.parent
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
            with open(tmp_path, "rb") as f_in:
                with gzip.open(out_path, "wb", compresslevel=1) as f_out:
                    shutil.copyfileobj(f_in, f_out, 1024 * 1024)
            tmp_path.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001 - 压缩失败不能杀死后台线程
            logger.warning("failed to compress rotated log %s", tmp_path, exc_info=True)

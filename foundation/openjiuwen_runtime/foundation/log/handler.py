# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

import gzip
import os
import shutil
import time
from logging import LogRecord
from logging.handlers import RotatingFileHandler
from pathlib import Path


class CompressedRotatingFileHandler(RotatingFileHandler):
    """Rotate and compress runtime logs into numbered gzip archives.

    maxAgeDays limits archive age. maxTotalBytes includes the active log,
    which is never removed. Zero disables the respective limit.
    """
    def __init__(
            self,
            filename: str,
            mode: str = "a",
            maxBytes: int = 0,
            backupCount: int = 0,
            encoding: str | None = None,
            delay: bool = False,
            *,
            maxAgeDays: int = 0,
            maxTotalBytes: int = 0,
    ):
        for name, value in (("maxAgeDays", maxAgeDays), ("maxTotalBytes", maxTotalBytes)):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        has_retention = maxAgeDays or maxTotalBytes
        if has_retention and (maxBytes <= 0 or backupCount <= 0):
            raise ValueError("log retention requires positive maxBytes and backupCount")
        self.max_age_days = maxAgeDays
        self.max_total_bytes = maxTotalBytes
        self._check_after_write = False
        self._ensure_log_dir(filename)
        super().__init__(
            filename, mode=mode, maxBytes=maxBytes, backupCount=backupCount, encoding=encoding, delay=delay
        )

    def _ensure_log_dir(self, filename: str) -> None:
        log_dir = os.path.dirname(filename)
        if log_dir and not os.path.exists(log_dir):
            os.makedirs(log_dir, exist_ok=True)

    def emit(self, record: LogRecord) -> None:
        super().emit(record)
        if self._check_after_write:
            # RotatingFileHandler writes the triggering record after doRollover returns.
            self._check_after_write = False
            try:
                self._prune_archives()
            except OSError:
                self.handleError(record)

    def _archive_slots(self) -> list[Path]:
        # Never include dated backups or slots outside the configured range.
        log = Path(self.baseFilename)
        return [log.with_name(f"{log.name}.{i}.gz") for i in range(1, self.backupCount + 1)]

    def _prune_archives(self) -> None:
        cutoff = time.time() - self.max_age_days * 86400
        total = Path(self.baseFilename).stat().st_size
        remaining = []
        for index, path in enumerate(self._archive_slots(), start=1):
            if path.is_symlink() or not path.is_file():
                continue
            stats = path.stat()
            if self.max_age_days and stats.st_mtime < cutoff:
                path.unlink(missing_ok=True)
                continue
            total += stats.st_size
            remaining.append((stats.st_mtime, -index, path, stats.st_size))

        if self.max_total_bytes and total > self.max_total_bytes:
            for _, _, path, size in sorted(remaining):
                path.unlink(missing_ok=True)
                total -= size
                if total <= self.max_total_bytes:
                    break

    def doRollover(self) -> None:
        """Rotate numbered archives, then enforce age and disk usage limits."""
        if self.backupCount <= 0:
            super().doRollover()
            return
        log = Path(self.baseFilename)
        slots = self._archive_slots()
        # Keep logging to the active file if a reserved slot is not a regular file.
        if any(path.is_symlink() or (path.exists() and not path.is_file()) for path in slots):
            return
        if self.stream:
            self.stream.close()
            self.stream = None

        slots[-1].unlink(missing_ok=True)
        for index in range(len(slots) - 1, 0, -1):
            if slots[index - 1].is_file():
                slots[index - 1].replace(slots[index])

        self._compress_file(self.baseFilename, log.with_name(f"{log.name}.1.gz"))
        self.stream = self._open()
        if self.max_age_days or self.max_total_bytes:
            self._prune_archives()
            self._check_after_write = bool(self.max_total_bytes)

    def _compress_file(self, src_path: str, dst_path: Path) -> None:
        """Compress the closed log and clear it after a successful copy."""
        with open(src_path, "rb") as f_in, gzip.open(dst_path, "xb") as f_out:
            shutil.copyfileobj(f_in, f_out)

        with open(src_path, "w", encoding=self.encoding) as f:
            f.truncate()

# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

import gzip
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from openjiuwen_runtime.foundation.log.handler import (
    CompressedRotatingFileHandler,
    _MAX_PENDING_ROTATING,
)


def _make_handler(tmp_path, *, backup_count=2, delay=False):
    handler = CompressedRotatingFileHandler(
        str(tmp_path / "app.log"),
        maxBytes=10**9,
        backupCount=backup_count,
        encoding="utf-8",
        delay=delay,
    )
    handler._pool = ThreadPoolExecutor(max_workers=1)
    return handler


def test_rollover_offloads_compression_and_reopens_stream(tmp_path):
    handler = _make_handler(tmp_path)
    started = threading.Event()
    release = threading.Event()
    real_compress = handler._compress_async

    def blocked_compress(*args, **kwargs):
        started.set()
        release.wait(5)
        real_compress(*args, **kwargs)

    handler._compress_async = blocked_compress
    handler.stream.write("before\n")
    handler.stream.flush()

    started_at = time.monotonic()
    handler.doRollover()
    elapsed = time.monotonic() - started_at

    assert elapsed < 1.0, "rollover must not wait for gzip"
    assert started.wait(2), "compression should run on the worker"
    gz = tmp_path / "app.log.1.gz"
    assert not gz.exists(), "compression is still blocked on the worker"

    handler.stream.write("after\n")
    handler.stream.flush()
    assert (tmp_path / "app.log").read_text(encoding="utf-8").strip() == "after"

    release.set()
    handler._pool.shutdown(wait=True)
    try:
        assert gz.exists()
        assert gzip.decompress(gz.read_bytes()).decode("utf-8").strip() == "before"
        assert not list(tmp_path.glob("*.rotating"))
    finally:
        handler.close()


def test_rollover_uses_fast_compression_level_and_cleans_tmp(tmp_path):
    handler = _make_handler(tmp_path)
    try:
        handler.stream.write("payload")
        handler.stream.flush()
        handler.doRollover()
        handler._pool.shutdown(wait=True)

        gz = tmp_path / "app.log.1.gz"
        raw = gz.read_bytes()
        assert gzip.decompress(raw) == b"payload"
        assert raw[8] == 4, "gzip XFL=4 marks compresslevel 1 (fastest)"
        assert not list(tmp_path.glob("*.rotating"))
    finally:
        handler.close()


def _wait_pool(handler):
    done = threading.Event()
    handler._pool.submit(done.set)
    assert done.wait(5), "gzip worker did not finish"


def test_backup_count_retains_latest_and_cleans_tmp(tmp_path):
    handler = _make_handler(tmp_path, backup_count=2)
    try:
        for text in ("one", "two", "three"):
            handler.stream.write(text)
            handler.stream.flush()
            handler.doRollover()
            _wait_pool(handler)
        handler._pool.shutdown(wait=True)

        assert gzip.decompress((tmp_path / "app.log.1.gz").read_bytes()) == b"three"
        assert gzip.decompress((tmp_path / "app.log.2.gz").read_bytes()) == b"two"
        assert not (tmp_path / "app.log.3.gz").exists()
        assert not list(tmp_path.glob("*.rotating"))
    finally:
        handler.close()


def test_rollover_keeps_one_failed_segment_and_drops_orphans(tmp_path):
    handler = _make_handler(tmp_path)
    orphan = tmp_path / f"app.log.{os.getpid()}.1.rotating"
    partial = tmp_path / f"app.log.{os.getpid()}.1.gz.partial"
    orphan.write_bytes(b"stale-rotate")
    partial.write_bytes(b"stale-partial")
    real_open = gzip.open

    def fail_open(*args, **kwargs):
        raise OSError("disk full")

    gzip.open = fail_open
    try:
        handler.stream.write("first")
        handler.stream.flush()
        handler.doRollover()
        _wait_pool(handler)
        handler.stream.write("second")
        handler.stream.flush()
        handler.doRollover()
        handler.stream.write("after")
        handler.stream.flush()
        _wait_pool(handler)
        assert not orphan.exists()
        assert not partial.exists()
        assert not list(tmp_path.glob("*.rotating"))
        assert not list(tmp_path.glob("*.partial"))
        assert (tmp_path / "app.log.failed").read_bytes() == b"second"
        assert (tmp_path / "app.log").read_text(encoding="utf-8") == "after"
    finally:
        gzip.open = real_open
        handler.close()


def test_sweep_does_not_delete_partial_being_written(tmp_path):
    handler = _make_handler(tmp_path)
    started = threading.Event()
    release = threading.Event()
    real_open = gzip.open

    def blocking_open(*args, **kwargs):
        handle = real_open(*args, **kwargs)
        started.set()
        assert release.wait(5)
        return handle

    gzip.open = blocking_open
    try:
        handler.stream.write("payload")
        handler.stream.flush()
        handler.doRollover()
        assert started.wait(2)
        partial = tmp_path / f"app.log.{os.getpid()}.1.gz.partial"
        assert partial.exists()
        handler._sweep_orphans(tmp_path, "app.log")
        assert partial.exists()
        release.set()
        handler._pool.shutdown(wait=True)
        assert gzip.decompress((tmp_path / "app.log.1.gz").read_bytes()) == b"payload"
        assert not partial.exists()
    finally:
        release.set()
        gzip.open = real_open
        handler.close()


def test_sweep_unlink_failure_logs_after_releasing_lock(tmp_path, monkeypatch, caplog):
    handler = _make_handler(tmp_path, delay=True)
    ours = tmp_path / f"app.log.{os.getpid()}.1.rotating"
    ours.write_bytes(b"ours")

    def fail_unlink(self, missing_ok=False):
        raise OSError("busy")

    monkeypatch.setattr(type(ours), "unlink", fail_unlink)
    try:
        with caplog.at_level("WARNING"):
            handler._sweep_orphans(tmp_path, "app.log")
        assert handler._inflight_lock.acquire(blocking=False)
        handler._inflight_lock.release()
        assert any("failed to remove rotated log" in record.message for record in caplog.records)
        assert ours.exists()
    finally:
        handler.close()


def test_sweep_reaps_only_this_process(tmp_path):
    handler = _make_handler(tmp_path, delay=True)
    ours = tmp_path / f"app.log.{os.getpid()}.1.rotating"
    foreign = tmp_path / "app.log.424242.1.rotating"
    ours.write_bytes(b"ours")
    foreign.write_bytes(b"foreign")
    try:
        handler._sweep_orphans(tmp_path, "app.log")
        assert not ours.exists()
        assert foreign.read_bytes() == b"foreign"
    finally:
        handler.close()


def test_backlog_full_keeps_one_failed_segment(tmp_path):
    handler = _make_handler(tmp_path)
    placeholders = {f"pad-{index}" for index in range(_MAX_PENDING_ROTATING)}
    try:
        with handler._inflight_lock:
            handler._inflight.update(placeholders)
        handler.stream.write("kept")
        handler.stream.flush()
        handler.doRollover()
        assert (tmp_path / "app.log.failed").read_bytes() == b"kept"
        assert not list(tmp_path.glob("*.rotating"))
    finally:
        with handler._inflight_lock:
            handler._inflight.difference_update(placeholders)
        handler._pool.shutdown(wait=False)
        handler.close()


def test_rollover_without_existing_file_reopens_stream(tmp_path):
    handler = _make_handler(tmp_path, delay=True)
    try:
        handler.doRollover()
        handler._pool.shutdown(wait=True)

        assert (tmp_path / "app.log").exists()
        assert not list(tmp_path.glob("*.rotating"))
    finally:
        handler.close()

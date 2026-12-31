# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

import logging
import os
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from openjiuwen_runtime.foundation.log import (
    CompressedRotatingFileHandler,
    get_logger,
    setup_logging,
)


class TestLog(TestCase):
    def test_max_bytes(self):
        with TemporaryDirectory() as directory:
            log_file = Path(directory) / "runtime.log"
            config = Path(__file__).parent.parent / "resources" / "config" / "max_bytes_logging.yaml"
            setup_logging(str(config), log_file=str(log_file))
            handler = next(
                item for item in logging.getLogger().handlers
                if isinstance(item, CompressedRotatingFileHandler)
            )
            try:
                logger = get_logger(__name__)
                for i in range(100):
                    logger.info("message %d", i)
                self.assertEqual(handler.max_age_days, 7)
                self.assertEqual(handler.max_total_bytes, 4096)
                self.assertTrue(log_file.with_suffix(".log.1.gz").is_file())
            finally:
                logging.getLogger().removeHandler(handler)
                handler.close()


class TestLogRetention(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "runtime.log"

    def handler(self, **kwargs):
        handler = CompressedRotatingFileHandler(
            str(self.path), maxBytes=64, backupCount=5, encoding="utf-8", **kwargs
        )
        self.addCleanup(handler.close)
        return handler

    def archive(self, suffix, size, days):
        path = self.path.with_name(f"runtime.log.{suffix}.gz")
        path.write_bytes(b"x" * size)
        when = time.time() - days * 86400
        os.utime(path, (when, when))
        return path

    def test_expired_archive_only(self):
        self.archive("1", 20, 1)
        self.archive("2", 20, 4)
        unrelated = self.archive("manual", 20, 5)
        self.handler(maxAgeDays=3).doRollover()
        self.assertTrue(self.path.with_suffix(".log.2.gz").exists())
        self.assertFalse(self.path.with_suffix(".log.3.gz").exists())
        self.assertEqual(unrelated.read_bytes(), b"x" * 20)

    def test_total_limit_includes_record_that_triggered_rollover(self):
        self.path.write_bytes(b"a" * 63)
        self.archive("1", 150, 1)
        handler = self.handler(maxTotalBytes=210)
        handler.emit(logging.makeLogRecord({"msg": "b" * 50}))
        self.assertFalse(self.path.with_suffix(".log.2.gz").exists())
        self.assertTrue(self.path.with_suffix(".log.1.gz").exists())
        self.assertEqual(self.path.read_text().strip(), "b" * 50)

    def test_age_and_size_apply_together_oldest_first(self):
        self.archive("1", 60, 1)
        self.archive("2", 70, 2)
        self.archive("3", 10, 7)
        self.handler(maxAgeDays=4, maxTotalBytes=120).doRollover()
        self.assertTrue(self.path.with_suffix(".log.2.gz").exists())
        self.assertFalse(self.path.with_suffix(".log.3.gz").exists())
        self.assertFalse(self.path.with_suffix(".log.4.gz").exists())

    def test_age_removes_only_expired_when_capacity_lenient(self):
        self.archive("1", 100, 2)
        self.archive("2", 100, 5)
        self.archive("3", 100, 1)
        self.handler(maxAgeDays=3, maxTotalBytes=1000).doRollover()
        self.assertFalse(self.path.with_suffix(".log.3.gz").exists())
        self.assertTrue(self.path.with_suffix(".log.2.gz").exists())
        self.assertTrue(self.path.with_suffix(".log.4.gz").exists())

    def test_capacity_removes_oldest_only(self):
        self.archive("1", 100, 2)
        self.archive("2", 100, 5)
        self.archive("3", 100, 1)
        self.handler(maxAgeDays=0, maxTotalBytes=280).doRollover()
        self.assertFalse(self.path.with_suffix(".log.3.gz").exists())
        self.assertTrue(self.path.with_suffix(".log.2.gz").exists())
        self.assertTrue(self.path.with_suffix(".log.4.gz").exists())

    def test_active_file_survives_budget_smaller_than_one_record(self):
        self.path.write_text("old")
        handler = self.handler(maxTotalBytes=1)
        handler.emit(logging.makeLogRecord({"msg": "x" * 70}))
        self.assertEqual(self.path.read_text().strip(), "x" * 70)
        self.assertFalse(self.path.with_suffix(".log.1.gz").exists())

    def test_no_policy_preserves_existing_count_limit(self):
        for number in range(1, 6):
            self.archive(str(number), number, 365 + number)
        self.handler().doRollover()
        self.assertEqual(len(list(self.path.parent.glob("runtime.log.*.gz"))), 5)
        self.assertEqual(self.path.with_suffix(".log.5.gz").stat().st_size, 4)

    def test_manual_backups_are_outside_the_budget(self):
        manual = [self.archive(suffix, 200, 30) for suffix in ("20261229", "01", "copy", "6")]
        self.handler(maxAgeDays=1, maxTotalBytes=100).doRollover()
        for path in manual:
            self.assertEqual(path.read_bytes(), b"x" * 200)
        self.assertTrue(self.path.with_suffix(".log.1.gz").is_file())

    def test_unusable_slot_does_not_interrupt_logging(self):
        self.path.write_bytes(b"a" * 63)
        reserved = self.path.with_suffix(".log.2.gz")
        reserved.mkdir()
        handler = self.handler(maxAgeDays=1)
        handler.emit(logging.makeLogRecord({"msg": "still active"}))
        self.assertTrue(reserved.is_dir())
        self.assertTrue(self.path.read_text().strip().endswith("still active"))

    def test_policy_requires_rotation(self):
        for kwargs in ({"maxBytes": 64}, {"backupCount": 3}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                CompressedRotatingFileHandler(str(self.path), maxTotalBytes=80, **kwargs)

    def test_invalid_limit_is_rejected_before_writing(self):
        for value in (-1, True, 1.5, "7"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.handler(maxAgeDays=value)
        self.assertFalse(self.path.exists())

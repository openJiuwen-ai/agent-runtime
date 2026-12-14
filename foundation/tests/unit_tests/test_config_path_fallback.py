# coding: utf-8
"""config.py 目录创建回退（_mkdir_with_fallback）单测。

BUG20261212437992：DEPLOY_DIR 指向「已存在但无写权限」的目录（如 D:\\tmp）时，
import 期 ``Settings()`` 裸 mkdir 抛 PermissionError [WinError 5] 炸掉 sidecar
进程（UI 呈现为 OA.05000050「服务不可用」）。修复后目录不可创建或不可写
（mkdir 失败或写探测失败，覆盖 Windows/POSIX 两类「存在但不可写」场景）
回退到按用户隔离的系统临时目录，Settings 构造不再失败且回退值写回配置。
"""

from __future__ import annotations

import logging
import os
import tempfile
from pathlib import Path

from openjiuwen_runtime.foundation.config import (
    _FALLBACK_ROOT_NAME,
    _mkdir_with_fallback,
    Settings,
)


def _expected_fallback_root(base: Path) -> Path:
    """与 _user_scoped_fallback_root 的契约保持一致（POSIX 按 uid 隔离）。"""
    name = _FALLBACK_ROOT_NAME if os.name == "nt" else f"{_FALLBACK_ROOT_NAME}-{os.getuid()}"
    return base / name


def _blocked_parent(tmp_path: Path) -> Path:
    """构造一个 mkdir 必失败的父路径：用普通文件占住目录位（跨平台可靠）。"""
    blocked = tmp_path / "blocked"
    blocked.write_text("a file where a directory is needed", encoding="utf-8")
    return blocked


def test_mkdir_with_fallback_creates_writable_dir(tmp_path: Path) -> None:
    target = tmp_path / "deploys"
    assert _mkdir_with_fallback(target, "DEPLOY_DIR") == target
    assert target.is_dir()


def test_mkdir_with_fallback_falls_back_when_unwritable(tmp_path: Path, monkeypatch, caplog) -> None:
    target = _blocked_parent(tmp_path) / "deploys"
    # 回退根定向到用例临时目录，不读写真实系统临时目录（隔离且防历史脏数据掩盖）
    temp_base = tmp_path / "tmp"
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(temp_base))
    with caplog.at_level(logging.WARNING):
        result = _mkdir_with_fallback(target, "DEPLOY_DIR")
    assert result == _expected_fallback_root(temp_base) / "deploys"
    assert result.is_dir()
    assert "无写权限" in caplog.text
    assert str(target) in caplog.text
    assert "DEPLOY_DIR" in caplog.text


def test_mkdir_with_fallback_probes_dir_that_only_mkdir_ok(
    tmp_path: Path, monkeypatch, caplog
) -> None:
    # mkdir 对「已存在」的目录静默成功（POSIX 上「存在但只读」即此类），
    # 必须靠写探测暴露不可写并回退，而不是误判成功。
    target = tmp_path / "deploys"
    target.mkdir()
    real_write_text = Path.write_text

    def denied_probe_write(self, *args, **kwargs):
        if self.parent == target:
            raise PermissionError(13, "Permission denied")
        return real_write_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", denied_probe_write)
    temp_base = tmp_path / "tmp"
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(temp_base))
    with caplog.at_level(logging.WARNING):
        result = _mkdir_with_fallback(target, "DEPLOY_DIR")
    assert result == _expected_fallback_root(temp_base) / "deploys"
    assert result.is_dir()
    assert "无写权限" in caplog.text


def test_mkdir_with_fallback_keeps_path_when_fallback_also_unwritable(
    tmp_path: Path, monkeypatch, caplog
) -> None:
    target = _blocked_parent(tmp_path) / "deploys"
    # 让系统临时目录本身也不可写（gettempdir 返回文件占位的路径）
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(_blocked_parent(tmp_path) / "tmp"))
    with caplog.at_level(logging.ERROR):
        result = _mkdir_with_fallback(target, "DEPLOY_DIR")
    # 双双失败：放弃创建，保留原路径交由运行时报错，进程不在 import 期崩
    assert result == target
    assert "不可用" in caplog.text


def test_settings_falls_back_and_rewrites_deploy_dir(tmp_path: Path, monkeypatch) -> None:
    blocked = _blocked_parent(tmp_path)
    dist = tmp_path / "dist"
    # 回退根定向到用例临时目录，不读写真实系统临时目录
    temp_base = tmp_path / "tmp"
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(temp_base))
    settings = Settings(DEPLOY_DIR=str(blocked / "deploys"), DIST_DIR=str(dist))
    # 回退值写回 DEPLOY_DIR（与 runtime 实际使用路径一致），构造不再抛异常
    deployed = Path(settings.DEPLOY_DIR)
    assert deployed.parent == _expected_fallback_root(temp_base).resolve()
    assert deployed.is_dir()
    # 可写的显式值保持不变
    assert settings.DIST_DIR == str(dist.resolve())
    assert Path(settings.DIST_DIR).is_dir()


def test_settings_keeps_writable_explicit_dirs(tmp_path: Path) -> None:
    deploy = tmp_path / "deploys"
    dist = tmp_path / "dist"
    settings = Settings(DEPLOY_DIR=str(deploy), DIST_DIR=str(dist))
    assert settings.DEPLOY_DIR == str(deploy.resolve())
    assert settings.DIST_DIR == str(dist.resolve())
    assert deploy.is_dir() and dist.is_dir()

# coding: utf-8
"""AgentRuntimeConfig 的 default_namespace 解析链(config.own_namespace):
POD_NAMESPACE env(显式覆盖/downward API)> in-cluster SA namespace 文件
(Pod 必挂,零部署配置)> "default"。模板 namespace 为空串时 AgentServer
落 default_namespace(k8s 层 falsy 兜底),见 resource_manager/k8s.py。
"""

from __future__ import annotations

import pytest

import agent_runtime.config as config_module
from agent_runtime.config import AgentRuntimeConfig


def _clear_ns_env(monkeypatch):
    monkeypatch.delenv("POD_NAMESPACE", raising=False)


def test_default_namespace_pod_namespace_when_injected(monkeypatch):
    _clear_ns_env(monkeypatch)
    monkeypatch.setattr(config_module, "_SA_NS_FILE", "/nonexistent")
    monkeypatch.setenv("POD_NAMESPACE", "runtime-own-ns")
    assert AgentRuntimeConfig.from_env().default_namespace == "runtime-own-ns"


def test_default_namespace_sa_file_fallback(monkeypatch, tmp_path):
    """env 未注入(存量部署无 POD_NAMESPACE)→ SA 文件兜底自身 ns——
    2026-09-17 cyz2 断层实录的回归锚点:镜像新代码 + 旧模板无注入。"""
    _clear_ns_env(monkeypatch)
    sa = tmp_path / "namespace"
    sa.write_text("cyz2\n")
    monkeypatch.setattr(config_module, "_SA_NS_FILE", str(sa))
    assert AgentRuntimeConfig.from_env().default_namespace == "cyz2"


def test_default_namespace_env_overrides_sa_file(monkeypatch, tmp_path):
    _clear_ns_env(monkeypatch)
    sa = tmp_path / "namespace"
    sa.write_text("from-sa-file\n")
    monkeypatch.setattr(config_module, "_SA_NS_FILE", str(sa))
    monkeypatch.setenv("POD_NAMESPACE", "pinned-ns")
    assert AgentRuntimeConfig.from_env().default_namespace == "pinned-ns"


def test_default_namespace_empty_pod_namespace_keeps_descending(
        monkeypatch, tmp_path):
    """env 设了空串 = 未设置,继续下探(or 链归一,防误配落死值)。"""
    monkeypatch.setenv("POD_NAMESPACE", "")
    sa = tmp_path / "namespace"
    sa.write_text("cyz2\n")
    monkeypatch.setattr(config_module, "_SA_NS_FILE", str(sa))
    assert AgentRuntimeConfig.from_env().default_namespace == "cyz2"


def test_default_namespace_literal_default(monkeypatch, tmp_path):
    """非 K8s(env 与 SA 文件皆无)→ 字面 default(本地/测试形态)。"""
    _clear_ns_env(monkeypatch)
    monkeypatch.setattr(config_module, "_SA_NS_FILE",
                        str(tmp_path / "nonexistent"))
    assert AgentRuntimeConfig.from_env().default_namespace == "default"


# ---- health_probe_timeout(AGENT_RUNTIME_HEALTH_PROBE_TIMEOUT,2026-10)----


def test_health_probe_timeout_default(monkeypatch):
    monkeypatch.delenv("AGENT_RUNTIME_HEALTH_PROBE_TIMEOUT", raising=False)
    assert AgentRuntimeConfig.from_env().health_probe_timeout == 3.0


def test_health_probe_timeout_env_overrides(monkeypatch):
    """AgentServer 慢启动/高负载被误杀半死时的调大入口。"""
    monkeypatch.setenv("AGENT_RUNTIME_HEALTH_PROBE_TIMEOUT", "8.5")
    assert AgentRuntimeConfig.from_env().health_probe_timeout == 8.5


def test_health_probe_timeout_invalid_falls_back(monkeypatch):
    """env 手误(非 float)留痕回退默认——与 _env_int 同纪律,配错可见。"""
    monkeypatch.setenv("AGENT_RUNTIME_HEALTH_PROBE_TIMEOUT", "3s")
    assert AgentRuntimeConfig.from_env().health_probe_timeout == 3.0


# ---- periodic refresh(AGENT_RUNTIME_PERIODIC_REFRESH_TIME/_TZ,2026-11)----


def _clear_periodic_env(monkeypatch):
    monkeypatch.delenv("AGENT_RUNTIME_PERIODIC_REFRESH_TIME", raising=False)
    monkeypatch.delenv("AGENT_RUNTIME_PERIODIC_REFRESH_TZ", raising=False)


def test_periodic_refresh_time_default_disabled(monkeypatch):
    _clear_periodic_env(monkeypatch)
    assert AgentRuntimeConfig.from_env().periodic_refresh_time == ""
    assert AgentRuntimeConfig.from_env().periodic_refresh_tz == "Asia/Shanghai"


def test_periodic_refresh_time_valid(monkeypatch):
    _clear_periodic_env(monkeypatch)
    monkeypatch.setenv("AGENT_RUNTIME_PERIODIC_REFRESH_TIME", "00:00")
    cfg = AgentRuntimeConfig.from_env()
    assert cfg.periodic_refresh_time == "00:00"
    assert cfg.periodic_refresh_tz == "Asia/Shanghai"


def test_periodic_refresh_time_multi_slot_list(monkeypatch):
    """每日多个触发时刻（逗号分隔）：归一化零填充、去重、升序。"""
    _clear_periodic_env(monkeypatch)
    monkeypatch.setenv("AGENT_RUNTIME_PERIODIC_REFRESH_TIME", "13:00,1:00")
    cfg = AgentRuntimeConfig.from_env()
    assert cfg.periodic_refresh_time == "01:00,13:00"


def test_periodic_refresh_time_dedupe(monkeypatch):
    _clear_periodic_env(monkeypatch)
    monkeypatch.setenv("AGENT_RUNTIME_PERIODIC_REFRESH_TIME",
                       "01:00, 01:00 ,13:00")
    assert AgentRuntimeConfig.from_env().periodic_refresh_time == "01:00,13:00"


@pytest.mark.parametrize("raw", ["01:00,24:00", "01:00,ab:cd", "01:00,", "01:00,,13:00"])
def test_periodic_refresh_time_multi_slot_invalid_raises(monkeypatch, raw):
    """列表中任一条非法（含空段）整体启动即炸——静默丢弃会少触发一轮而
    运维不自知。"""
    _clear_periodic_env(monkeypatch)
    monkeypatch.setenv("AGENT_RUNTIME_PERIODIC_REFRESH_TIME", raw)
    with pytest.raises(ValueError):
        AgentRuntimeConfig.from_env()


def test_periodic_refresh_time_off_means_disabled(monkeypatch):
    _clear_periodic_env(monkeypatch)
    monkeypatch.setenv("AGENT_RUNTIME_PERIODIC_REFRESH_TIME", "off")
    assert AgentRuntimeConfig.from_env().periodic_refresh_time == ""


def test_periodic_refresh_time_hour_without_leading_zero(monkeypatch):
    """无前导零的写法合法，归一化为零填充（与标记 field/日志口径一致）。"""
    _clear_periodic_env(monkeypatch)
    monkeypatch.setenv("AGENT_RUNTIME_PERIODIC_REFRESH_TIME", "2:30")
    assert AgentRuntimeConfig.from_env().periodic_refresh_time == "02:30"


@pytest.mark.parametrize("raw", ["24:00", "00:60", "00:7", "00", "ab:cd"])
def test_periodic_refresh_time_invalid_raises(monkeypatch, raw):
    """定时刷新时刻配错必须启动即炸——静默禁用会让运维误以为已生效
    而实际从不触发（与 _env_redis_lua 同纪律,不走 _env_int 的回退）。"""
    _clear_periodic_env(monkeypatch)
    monkeypatch.setenv("AGENT_RUNTIME_PERIODIC_REFRESH_TIME", raw)
    with pytest.raises(ValueError):
        AgentRuntimeConfig.from_env()


def test_periodic_refresh_tz_env_override(monkeypatch):
    _clear_periodic_env(monkeypatch)
    monkeypatch.setenv("AGENT_RUNTIME_PERIODIC_REFRESH_TIME", "02:30")
    monkeypatch.setenv("AGENT_RUNTIME_PERIODIC_REFRESH_TZ", "local")
    cfg = AgentRuntimeConfig.from_env()
    assert cfg.periodic_refresh_time == "02:30"
    assert cfg.periodic_refresh_tz == "local"

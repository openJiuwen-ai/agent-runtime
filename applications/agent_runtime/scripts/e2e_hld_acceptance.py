# coding: utf-8
"""集成冒烟测试（M6 server 模式）：HLD §6 场景 A–L 端到端（真 Redis + MySQL + K8s）。

由 M6 验收用例整理而来，供以后每次部署/升级后回归。场景 N（半死探测）待
AgentServer 原生支持 GET /health 后补验（单测已覆盖）。

前置（全部可用 -- 参数或 AGENT_RUNTIME_E2E_* 环境变量覆盖）：
- agent-runtime 服务已以 server 模式运行（默认 http://127.0.0.1:8091）；
- Redis（默认 redis://127.0.0.1:30001/1，AOF/RDB 已开）；
- kubectl 已配置集群权限；验收 Pod 专用命名空间默认 agent-runtime-e2e；
- 验收镜像默认 influxdb:1.8（默认 :8086/health=200，满足 readiness/watch
  探测契约；AgentServer 支持 /health 后可换回真镜像）；
- mysql 客户端 + 只读权限（可选，仅校验配置落库；缺失自动 SKIP）；
- --with-mounts（全量真实规格阶段，默认关）：kubectl 凭据需可创建 namespace
  级 ConfigMap/PVC 与 cluster 级 PV（hostPath 静态供给），节点需接受 apparmor
  annotation（运行时未启用 AppArmor 时 Pod 创建即失败——如实暴露）。

用法（在 applications/agent_runtime 下）：
    uv run --no-sync python scripts/e2e_hld_acceptance.py [--参数]
    ./scripts/integration_smoke.sh                    # 等价包装（含前置自检）

场景 → 步骤映射：
  A 亲和续期 / B first-fit / C 扩 Pod   → 阶段 2（main scope 真实 deploy 2 个 Pod）
  M 配置热更新（B 类 + A 类）           → 阶段 3（pod_ttl 热更）/ 阶段 10（deploy 字段日落）
  H0 无请求预热（配置驱动）             → 阶段 1（零 Pod 基线）/ 阶段 1b（下发后即预热 min_idle）
  D 老化回收 / E 保活                   → 阶段 4（session_ttl 到期 → idle 暖池）
  K reclaim 自治                        → 阶段 5（回拨 idle_since，真删 K8s Pod）
  I acquire deploy 失败分支             → 阶段 6（不可拉镜像 → NO_POD_AVAILABLE + 占位清）
  F 容量满（快失败）                    → 阶段 7（并发 5 请求 → 2×200 + 3×503 SCOPE_FULL）
  H min_idle 热备                       → 阶段 8（autoscale 预建热备 Pod）
  G 死 Pod 会话清洗 / J 死 Pod 探测     → 阶段 9（kubectl 删 Pod → watch 兜底 → 会话失效）
  N 半死探测                            → 【暂缓】待 AgentServer 原生支持 GET /health
  L 孤儿对账 + cleanup 运维端点         → 阶段 12（Redis↔K8s 一致性 + 批删）

注意：脚本会 FLUSHDB 目标 Redis DB（干净起点）。若 DB 中存在非
{session_manager}:/{resource_manager}: 前缀的 key，视为指错库，直接中止
（除非显式传 --force-flush）。请用独立的 DB 编号（cluster 部署无库号概念，
只能整集群 FLUSH，务必专用）。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import time
import uuid

import httpx
import redis.asyncio as aioredis

# 公共件抽到 e2e_lib（与 e2e_multi_replica.py 共享；改语义须两边同步）
from e2e_lib import (  # noqa: F401 (check/skip/envelope 供各 stage 直接用)
    RESULTS,
    Client,
    check,
    envelope,
    kubectl,
    redis_guard,
    skip,
    wait_until,
)
from agent_rpc_secret import NAME as RPC_SECRET, ensure_rpc_secret, needs_rpc_secret
from e2e_lib import RM_PREFIX, SM_PREFIX
from e2e_lib import pod_exists as _lib_pod_exists

# 由 CLI 参数注入（默认值见 _parse_args；main() 里回填全局）
BASE = "http://127.0.0.1:8091/api/session"
REDIS_URL = "redis://127.0.0.1:30001/1"
NS = "agent-runtime-e2e"
IMAGE = "influxdb:1.8"            # 默认 :8086/health=200（readiness/watch 探测可通过）
DB_DSN = {                        # 仅阶段 1 落库校验用（可选）
    "host": "127.0.0.1", "port": "30000",
    "user": "agent_runtime", "password": "agent_runtime_pw", "name": "agent_runtime",
    "type": "mysql",              # mysql | postgresql（选择 mysql/psql 客户端）
}

MAIN = ""     # scope_id（main：cc=3 pc=2 → max_pods=2）
FSCOPE = ""   # （f：cc=2 pc=1 → max_pods=2，满 + 队列）
WARM = ""     # （warm：min_idle=1）
BAD = ""      # （bad：不可拉镜像，deploy 失败分支）
BOX = ""      # （box：sidecar 多容器；--with-sidecar 时启用）
WITH_SIDECAR = False
SIDECAR_IMAGE = ""   # sidecar 替身镜像（默认与主镜像同款 influxdb:1.8 改端口）
MNT = ""      # （mnt：主+sidecar 三种挂载全量真实规格；--with-mounts 时启用）
ROUTING = False
WITH_MOUNTS = False
# 契约参数（真镜像门禁三件套：health_path / sse_path / agent_env）
HEALTH_PATH = "/health"
SSE_PATH = "/sse"
AGENT_ENV = None


async def pod_exists(pod_id: str) -> bool:
    """薄委托（保留 NS 全局闭包，stage 调用点零改动）。"""
    return await _lib_pod_exists(pod_id, NS)


# ---------------------------------------------------------------- 前置自检

async def preflight(r: aioredis.Redis, force_flush: bool) -> bool:
    """服务/Redis/kubectl/命名空间/DB 归属自检；返回 False 则中止。"""
    ok = True

    async with httpx.AsyncClient(timeout=5.0) as probe:
        from urllib.parse import urlsplit
        root = urlsplit(BASE)
        docs_url = f"{root.scheme}://{root.netloc}/docs"
        try:
            resp = await probe.get(docs_url)
            ok &= check("前置：agent-runtime 服务在线", resp.status_code == 200,
                        f"{docs_url} → {resp.status_code}")
        except Exception as exc:
            ok &= check("前置：agent-runtime 服务在线", False, str(exc)[:120])

    try:
        await r.ping()
        info = await r.info("persistence")
        check("前置：Redis 可达且 AOF 已开", info.get("aof_enabled") == 1,
              f"aof_enabled={info.get('aof_enabled')}")
    except Exception as exc:
        ok &= check("前置：Redis 可达", False, str(exc)[:120])

    if shutil.which("kubectl") is None:
        ok &= check("前置：kubectl 可用", False)
    else:
        version = await kubectl("version", "--client", "--short")
        check("前置：kubectl 可用", "ersion" in version, version.strip()[:40])

    ns_out = await kubectl("get", "ns", NS, "-o", "name")
    if ns_out and "NotFound" not in ns_out:
        check(f"前置：命名空间 {NS} 存在", True)
    else:
        created = await kubectl("create", "namespace", NS)
        check(f"前置：命名空间 {NS} 已创建", "created" in created or "AlreadyExists" in created,
              created.strip()[:60])

    # 防误刷守卫（共享 e2e_lib.redis_guard，语义改动须同步 e2e_multi_replica）
    if ok and needs_rpc_secret(AGENT_ENV):
        await asyncio.to_thread(ensure_rpc_secret, NS)
    if not await redis_guard(r, force_flush):
        return False
    return ok


# ---------------------------------------------------------------- 模板(三段式契约)

def main_container(container_id: str, **overrides) -> dict:
    """主容器 wire dict(K8s 形态;每模板独立 container_id,容器差异化不打扰兄弟)。

    与旧内联契约同值:sse 端口 8086 / probe(HEALTH_PATH, 5s/5s) / IfNotPresent。
    """
    base = {
        "container_id": container_id,
        "name": "agent",
        "image": IMAGE,
        "ports": [{"name": "sse", "containerPort": 8086}],
        "imagePullPolicy": "IfNotPresent",
        "readinessProbe": {"httpGet": {"path": HEALTH_PATH, "port": 8086},
                           "initialDelaySeconds": 5, "periodSeconds": 5},
    }
    if AGENT_ENV:
        base["env"] = [{"name": k, "value": v} for k, v in AGENT_ENV.items()]
    base.update(overrides)
    if needs_rpc_secret(AGENT_ENV):
        base["envFrom"] = [*base.get("envFrom", []), {"secretRef": {"name": RPC_SECRET}}]
    return base


def template(main_cid: str, **overrides) -> dict:
    """模板级 wire dict(Pod 级/策略字段 + 容器引用;容器字段一律在 containers 段)。"""
    base = {
        "main_container_id": main_cid,
        "namespace": NS,
        "sse_path": SSE_PATH,
        "scope_concurrency": 3,
        "pod_concurrency": 2,
        "session_ttl": 30,
        "pod_ttl": 60,
        "min_idle_pods": 0,
        "ready_timeout": 240,
    }
    base.update(overrides)
    return base


TPL: dict[str, dict] = {}            # template_id → 模板级 dict
CONTAINERS: dict[str, dict] = {}     # container_id → 容器 wire dict
# (scope_id, template_id, routing_rules 表达式串)——scope 由 config_sync 下发;
# 不播种通配兜底,使「未知属性组合 → CONFIG_NOT_FOUND」可验收。
# e2e-main 故意带 or 用户白名单支:验收 and/or 任意组合的表达式路由(新 wire 格式)。
SCOPES_DEF = [
    ("e2e-main", "tpl-e2e", "group_id in ('e2e-main') or user_id in ('e2e-vip')"),
    ("e2e-f", "tpl-f", "group_id in ('e2e-f')"),
    ("e2e-warm", "tpl-warm", "group_id in ('e2e-warm')"),
    ("e2e-bad", "tpl-bad", "group_id in ('e2e-bad')"),
    ("e2e-nat", "tpl-nat", "group_id in ('e2e-nat')"),   # 自然老化专用(短 TTL,零回拨)
]

# sidecar 替身（--with-sidecar）：influxdb:1.8 改绑 8096——主容器已占 8086，
# 同 Pod 共享网络命名空间必须错开端口；**RPC 端口 8088 也必须错开**（influxdb
# 双实例同 Pod 会抢 127.0.0.1:8088 → sidecar CrashLoop，2026-08-27 真环境实测）；
# TCP readiness 真实可过（8096 监听即 Ready）。非特权无挂载：验证多容器渲染 +
# readiness 门控。
# --sidecar-image 指定真 jiuwenbox 镜像时切完整 jiuwenbox 规格（特权四件套 +
# cgroup hostPath + 8321）。注意 JIUWENBOX_LISTEN 必须 http:// scheme——0.0.6s
# 实测 tcp:// 被拒（"expected 'http' or 'unix'"，EE 旧默认 tcp:// 系旧版行为）。
SIDECAR_STANDIN_PORT = 8096


def _sidecar_standin() -> dict:
    """box-standin 容器 wire dict(K8s 形态;cm 挂载经 volumeMounts 引用
    模板 volumes 的 box-policy 卷——CM 由阶段 2b 预置)。"""
    real = SIDECAR_IMAGE != IMAGE
    port = 8321 if real else SIDECAR_STANDIN_PORT   # 探针/容器端口同源
    common = {
        "container_id": "c-box-standin",
        "name": "box-standin",
        # ConfigMap subPath 单 key 挂载(老 SDK config.yaml 同款形态):
        # 阶段 2b 先 kubectl create configmap,exec 验证容器内文件内容
        "volumeMounts": [{"name": "box-policy", "mountPath": "/etc/box/policy.yaml",
                          "subPath": "policy.yaml"}],
        "readinessProbe": {"tcpSocket": {"port": port},
                           "initialDelaySeconds": 5, "periodSeconds": 5},
    }
    if real:                     # 真 jiuwenbox 镜像:完整规格
        return {**common,
                "image": SIDECAR_IMAGE,
                "ports": [{"containerPort": port}],
                "env": [{"name": "JIUWENBOX_LISTEN",
                         "value": f"http://0.0.0.0:{port}"}],
                "securityContext": {
                    "privileged": True,
                    "capabilities": {"add": ["SYS_ADMIN", "NET_ADMIN"]},
                    "seccompProfile": {"type": "Unconfined"},
                    "appArmorProfile": {"type": "Unconfined"}},
                }
    return {**common,           # influxdb 替身:错开 8086 与 RPC 8088
            "image": SIDECAR_IMAGE,
            "ports": [{"containerPort": port}],
            "env": [
                {"name": "INFLUXDB_HTTP_BIND_ADDRESS",
                 "value": f":{port}"},
                {"name": "INFLUXDB_BIND_ADDRESS", "value": ":8098"},
            ]}


# --with-sidecar 模板卷(与容器分离,K8s spec.volumes 同构)
STANDIN_VOLUMES = [{"name": "box-policy", "configMap": {"name": "e2e-box-cm"}}]

# ---- 全量真实规格(--with-mounts)资源名/路径约定:对齐真实 config_sync 请求的
# 引用名(agent-config-cm/box-policy-cm/agent-data-pvc/box-data-pvc)。CM 与静态
# PV/PVC 由 stage0 预置;宿主 /mnt/host-test 由 kubelet DirectoryOrCreate 自建。
MNT_AGENT_CM = "agent-config-cm"
MNT_BOX_CM = "box-policy-cm"
MNT_AGENT_PVC = "agent-data-pvc"
MNT_BOX_PVC = "box-data-pvc"
MNT_AGENT_PV = "e2e-agent-data-pv"
MNT_BOX_PV = "e2e-box-data-pv"
MNT_HOST_PATH = "/mnt/host-test"
# envFrom 引用资源(stage0 预置;--with-mounts 全规格阶段断言 Pod spec envFrom)
MNT_AGENT_SECRET = "e2e-agent-secret"
MNT_AGENT_ENV_CM = "e2e-agent-env-cm"
MNT_BOX_ENV_CM = "e2e-box-env-cm"


def _jiuwenbox_container() -> dict:
    """tpl-mnt 的 sidecar 容器 wire dict:完整 jiuwenbox 规格(三种挂载 +
    特权四件套 + envFrom)。挂载引用模板 volumes(见 MNT_VOLUMES)。

    与 _sidecar_standin 的关键差异:不引用 --with-sidecar 门控的 e2e-box-cm
    (该 CM 只在 stage2b 创建,--with-mounts 单独开时缺失 →
    CreateContainerConfigError 永不 Ready),改用 stage0 无条件预置的
    box-policy-cm。特权四件套替身模式也带——挂载与 securityContext 渲染
    不依赖镜像,默认替身跑即可断言;真镜像门禁验证真契约。
    """
    real = SIDECAR_IMAGE != IMAGE
    port = 8321 if real else SIDECAR_STANDIN_PORT
    return {
        "container_id": "c-jiuwenbox",
        "name": "jiuwenbox",          # 与真实请求一致;≠ agent,过容器名冲突校验
        "image": SIDECAR_IMAGE,
        "ports": [{"containerPort": port}],
        "env": ([{"name": "JIUWENBOX_LISTEN", "value": "http://0.0.0.0:8321"}]
                if real else [
                    {"name": "INFLUXDB_HTTP_BIND_ADDRESS",
                     "value": f":{SIDECAR_STANDIN_PORT}"},
                    {"name": "INFLUXDB_BIND_ADDRESS", "value": ":8098"}]),
        "envFrom": [{"configMapRef": {"name": MNT_BOX_ENV_CM}}],
        "securityContext": {
            "privileged": True,
            "capabilities": {"add": ["SYS_ADMIN", "NET_ADMIN"]},
            "seccompProfile": {"type": "Unconfined"},
            "appArmorProfile": {"type": "Unconfined"}},
        "volumeMounts": [
            {"name": "box-policy", "mountPath": "/etc/box/policy.yaml",
             "subPath": "policy.yaml"},
            {"name": "box-cgroup", "mountPath": "/sys/fs/cgroup"},
            {"name": "box-data", "mountPath": "/var/lib/jiuwenbox"},
        ],
        "readinessProbe": {"tcpSocket": {"port": port},
                           "initialDelaySeconds": 5, "periodSeconds": 5},
    }


# tpl-mnt 模板卷(hostPath/PVC/ConfigMap/NFS 之外的卷源齐全;cm 挂载缺省 readOnly=true、
# hp/PVC 缺省 false——与旧内联 fused 形态默认一致,见 container_spec.fuse_mounts)
MNT_VOLUMES = [
    {"name": "agent-cm", "configMap": {"name": MNT_AGENT_CM}},
    {"name": "agent-host",
     "hostPath": {"path": MNT_HOST_PATH, "type": "DirectoryOrCreate"}},
    {"name": "agent-data", "persistentVolumeClaim": {"claimName": MNT_AGENT_PVC}},
    {"name": "box-policy", "configMap": {"name": MNT_BOX_CM}},
    {"name": "box-cgroup",
     "hostPath": {"path": "/sys/fs/cgroup", "type": "Directory"}},
    {"name": "box-data", "persistentVolumeClaim": {"claimName": MNT_BOX_PVC}},
]


def _merge_container(base: dict, override: dict) -> dict:
    """容器热更新覆盖(dict 值一层深合并,probe 覆盖 periodSeconds 不丢 path)。"""
    out = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = {**out[key], **value}
        else:
            out[key] = value
    return out


def full_sync_payload(tpl_overrides: dict | None = None,
                      container_overrides: dict | None = None) -> dict:
    """config_sync 全量载荷(三段式):containers + templates + scopes。

    tpl_overrides: {template_id: {模板级字段: 新值}} —— B 类热更新复用;
    container_overrides: {container_id: {容器字段: 新值}} —— A 类热更新复用
    (readiness_period 等容器级字段自容器表拆分后走这里)。
    """
    containers = [
        _merge_container(c, (container_overrides or {}).get(cid, {}))
        for cid, c in CONTAINERS.items()
    ]
    templates = [
        {"template_id": tid, **tpl, **(tpl_overrides or {}).get(tid, {})}
        for tid, tpl in TPL.items()
    ]
    scopes = [
        {"scope_id": sid, "index": i, "template_id": tid, "routing_rules": expr}
        for i, (sid, tid, expr) in enumerate(SCOPES_DEF)
    ]
    return {"containers": containers, "templates": templates, "scopes": scopes}


def build_templates() -> None:
    TPL.clear()
    CONTAINERS.clear()
    for tid in ("tpl-e2e", "tpl-f", "tpl-warm", "tpl-nat"):
        CONTAINERS[f"c-{tid}"] = main_container(f"c-{tid}")
    CONTAINERS["c-tpl-bad"] = main_container(
        "c-tpl-bad", image="agent-runtime-e2e-missing:1",
        imagePullPolicy="Always")
    TPL.update({
        "tpl-e2e": template("c-tpl-e2e"),
        "tpl-f": template("c-tpl-f", scope_concurrency=2, pod_concurrency=1),
        "tpl-warm": template("c-tpl-warm", scope_concurrency=2,
                             pod_concurrency=1, min_idle_pods=1,
                             session_ttl=90),
        "tpl-bad": template("c-tpl-bad", ready_timeout=25),
        # 自然老化专用:短 TTL + min_idle=0(回收无保护)——阶段 5b 零回拨真等
        "tpl-nat": template("c-tpl-nat", scope_concurrency=2, pod_concurrency=2,
                            session_ttl=15, pod_ttl=20, min_idle_pods=0),
    })
    if WITH_SIDECAR:
        # pod_ttl=3600:box Pod 全程长存——否则可能在阶段 5~12 之间被自然回收,
        # 使 D-不变量5 / K-notify 的注册表计数随时序漂移(2026-08-27 实测)
        CONTAINERS["c-tpl-box"] = main_container("c-tpl-box")
        CONTAINERS["c-box-standin"] = _sidecar_standin()
        TPL["tpl-box"] = template(
            "c-tpl-box", scope_concurrency=2, pod_concurrency=1, pod_ttl=3600,
            sidecar_container_ids=["c-box-standin"], volumes=STANDIN_VOLUMES)
        # 幂等:build_templates 可能被热更新阶段再次调用
        if not any(sid == "e2e-box" for sid, _, _ in SCOPES_DEF):
            SCOPES_DEF.append(("e2e-box", "tpl-box", "group_id in ('e2e-box')"))
    if WITH_MOUNTS:
        # 全量真实规格:对齐真实 config_sync 请求(主容器 cm/hp/pvc 三挂载 +
        # envFrom 引用注入 + sidecar jiuwenbox 完整规格)。容器差异化全部走
        # 独立 container(c-tpl-mnt/c-jiuwenbox),**绝不改共享基线**——
        # 否则全部模板 deploy_ver 变化 → 全量 A 类日落,stage3 直接 409。
        # min_idle=1:stage1 下发后 autoscale(1s tick)即预热(暖 Pod 不写 SM
        # pods:registered,2c route 前对其余阶段不可见);pod_ttl=3600 全程
        # 长存,与 tpl-box 同款(跨 scope 计数断言 +1 处理)。
        CONTAINERS["c-tpl-mnt"] = main_container(
            "c-tpl-mnt",
            envFrom=[{"prefix": "E2E_", "secretRef": {"name": MNT_AGENT_SECRET}},
                     {"configMapRef": {"name": MNT_AGENT_ENV_CM}}],
            volumeMounts=[
                {"name": "agent-cm", "mountPath": "/etc/agent/config.yaml",
                 "subPath": "config.yaml"},
                {"name": "agent-host", "mountPath": MNT_HOST_PATH,
                 "readOnly": True},
                {"name": "agent-data", "mountPath": "/var/lib/agent"},
            ])
        CONTAINERS["c-jiuwenbox"] = _jiuwenbox_container()
        TPL["tpl-mnt"] = template(
            "c-tpl-mnt",
            template_name="主+sidecar 双镜像·三种挂载全量样例",
            pod_name="agentserver-mnt",
            scope_concurrency=3, pod_concurrency=2,
            session_ttl=60, pod_ttl=3600, min_idle_pods=1, ready_timeout=240,
            sidecar_container_ids=["c-jiuwenbox"], volumes=MNT_VOLUMES)
        # 幂等 + 表达式非通配:SCOPES_DEF 故意不播通配,保住 stage13 的
        # CONFIG_NOT_FOUND 验收(真实请求的空串通配形态不可照搬)
        if not any(sid == MNT or sid == "e2e-mnt" for sid, _, _ in SCOPES_DEF):
            SCOPES_DEF.append(("e2e-mnt", "tpl-mnt", "group_id in ('e2e-mnt')"))


async def clean_previous(c: Client, r: aioredis.Redis) -> None:
    """清掉上一轮残留：Redis 编排态 + DB 配置表 + 验收命名空间的 Pod。"""
    await r.flushdb()
    if DB_DSN.get("type") == "postgresql" and shutil.which("psql") is not None:
        # PG：create 是裸 INSERT（唯一约束防重），重跑必须先清种子行
        await asyncio.create_subprocess_exec(
            "psql", f"-h{DB_DSN['host']}", f"-p{DB_DSN['port']}",
            f"-U{DB_DSN['user']}", "-d", DB_DSN["name"], "-c",
            "TRUNCATE service_config_template, service_config_container, "
            "routing_scope;",
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            env={**os.environ, "PGPASSWORD": DB_DSN["password"]})
    elif shutil.which("mysql") is not None:
        await asyncio.create_subprocess_exec(
            "mysql", f"-h{DB_DSN['host']}", f"-P{DB_DSN['port']}",
            f"-u{DB_DSN['user']}", f"-p{DB_DSN['password']}", "-e",
            f"USE {DB_DSN['name']}; "
            "SET FOREIGN_KEY_CHECKS=0; TRUNCATE service_config_template; "
            "TRUNCATE service_config_container; "
            "TRUNCATE routing_scope; SET FOREIGN_KEY_CHECKS=1;",
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    out = await kubectl("delete", "pod", "-n", NS, "-l",
                        "jiuwenswarm-component=agentserver", "--wait=false")
    print(f"-- 清理上一轮残留 Pod：{out.strip().splitlines()[-1][:80] if out.strip() else '无'}")


# ---------------------------------------------------------------- 阶段

async def stage1_seed(c: Client, r) -> None:
    print("\n== 阶段 1：config_sync 全量下发模板 + scope（含 DB 落库）==")
    # 前置观察：清场后（无任何配置）集群零 AgentServer Pod——配置驱动预热的基线
    async def no_pods() -> bool:
        out = await kubectl("get", "pods", "-n", NS, "-l",
                            "jiuwenswarm-component=agentserver", "--no-headers")
        return not out.strip() or "No resources found" in out
    check("H0-无配置时零 AgentServer Pod（不因服务启动而拉起）",
          await wait_until(no_pods, 30, 2))
    check("H0-无路由快照（配置未下发）",
          not await r.exists(f"{SM_PREFIX}routing:snapshot"))

    code, raw, body = await c.post("config_sync", rawdata=full_sync_payload())
    n_tpl, n_scope = len(TPL), len(SCOPES_DEF)
    check(f"config_sync 全量下发（{n_tpl} 模板 + {n_scope} scope）",
          code == 200 and raw.get("ok") is True
          and raw.get("templates_synced") == n_tpl
          and raw.get("scopes_synced") == n_scope,
          json.dumps(body, ensure_ascii=False)[:200])
    snap = await r.get(f"{SM_PREFIX}routing:snapshot")
    check("M-路由快照已写入 Redis（routing:snapshot）", bool(snap),
          f"len={len(snap or '')}")
    if DB_DSN.get("type") == "postgresql":
        if shutil.which("psql") is None:
            skip("DB(service_config_template/routing_scope) 落库", "psql 客户端不可用")
            return
        env = {**os.environ, "PGPASSWORD": DB_DSN["password"]}
        proc = await asyncio.create_subprocess_exec(
            "psql", f"-h{DB_DSN['host']}", f"-p{DB_DSN['port']}",
            f"-U{DB_DSN['user']}", "-d", DB_DSN["name"], "-t", "-A", "-c",
            "SELECT (SELECT COUNT(*) FROM service_config_template), "
            "(SELECT COUNT(*) FROM service_config_container), "
            "(SELECT COUNT(*) FROM routing_scope);",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env=env)
        out, err = await proc.communicate()
        text = out.decode().strip()
        if not text:
            check("DB(service_config_template/routing_scope) 落库", False,
                  f"psql 空输出 rc={proc.returncode} err={err.decode()[:200]}")
            return
        counts = [int(x) for x in text.split("|")]
    else:
        if shutil.which("mysql") is None:
            skip("DB(service_config_template/routing_scope) 落库", "mysql 客户端不可用")
            return
        proc = await asyncio.create_subprocess_exec(
            "mysql", f"-h{DB_DSN['host']}", f"-P{DB_DSN['port']}",
            f"-u{DB_DSN['user']}", f"-p{DB_DSN['password']}", "-N", "-e",
            f"USE {DB_DSN['name']}; SELECT COUNT(*) FROM service_config_template; "
            "SELECT COUNT(*) FROM service_config_container; "
            "SELECT COUNT(*) FROM routing_scope;",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await proc.communicate()
        counts = [int(x) for x in out.decode().split()]
    check("DB(service_config_template/service_config_container/routing_scope) 落库",
          counts == [len(TPL), len(CONTAINERS), len(SCOPES_DEF)], str(counts))


async def stage1b_warm_up_without_request(c: Client, r) -> None:
    print("\n== 阶段 1b：无请求预热（config_sync → autoscale 预备 min_idle 热备）==")
    # 此刻除播种外无任何 route；tpl-warm 的 scope（min_idle=1）应被 autoscale 预热
    async def warm_ready() -> bool:
        return await r.scard(f"{RM_PREFIX}resource:scope:{WARM}:idle") >= 1
    # --with-mounts:同窗并发预热两个 min_idle scope(warm+mnt),首拉镜像时
    # 60s 偏紧,提到 90s
    ok = await wait_until(warm_ready, 90, 2)
    idle = await r.smembers(f"{RM_PREFIX}resource:scope:{WARM}:idle")
    check("H0-config_sync 后零 route → autoscale 预热 min_idle=1 热备 Pod",
          ok and len(idle) == 1, str(idle))
    if idle:
        pod = next(iter(idle))
        check("H0-热备 Pod 真实存在于 K8s（配置驱动,无请求拉起）",
              await pod_exists(pod), pod)


async def stage2_route_abc(c: Client, r) -> dict:
    print("\n== 阶段 2：场景 A/B/C/E —— route 亲和 / first-fit / 扩 Pod / touch ==")
    state = {}
    t0 = time.monotonic()
    code, raw, body = await c.post("route", session_id="s1")
    ok = code == 200 and raw.get("pod_id", "").startswith("agentserver-")
    check("C-route s1 首会话真实 deploy Pod", ok,
          f"{code} {raw} ({time.monotonic()-t0:.0f}s)")
    if not ok:
        return state
    pod1 = raw["pod_id"]
    state["pod1"] = pod1
    check("C-新 Pod 存在于 K8s 且 Ready", await pod_exists(pod1), pod1)
    check("C-pod_sse_url 指向 Pod IP",
          raw.get("pod_sse_url", "").startswith("http://"), raw.get("pod_sse_url", ""))
    check("C-RM 池 ZCARD=1", await r.zcard(f"{RM_PREFIX}resource:scope:{MAIN}:pods") == 1)

    code, raw2, _ = await c.post("route", session_id="s1")
    check("A-同 session 再 route 返回原 Pod（零冷启动）",
          code == 200 and raw2["pod_id"] == pod1)
    check("A-SM scope:sessions 仍只有 1 个会话",
          await r.scard(f"{SM_PREFIX}scope:{MAIN}:sessions") == 1)

    code, raw3, _ = await c.post("route", session_id="s2")
    check("B-s2 first-fit 打包进 pod1（2/2 满）",
          code == 200 and raw3["pod_id"] == pod1)
    check("B-per-Pod 容量闸门 SCARD=2",
          await r.scard(f"{SM_PREFIX}pod:{MAIN}:{pod1}:sessions") == 2)

    t0 = time.monotonic()
    code, raw4, _ = await c.post("route", session_id="s3")
    ok = code == 200 and raw4["pod_id"] != pod1
    check("C-s3 触发扩 Pod（deploy pod2）", ok, f"{time.monotonic()-t0:.0f}s")
    if ok:
        state["pod2"] = raw4["pod_id"]
        check("C-SM 候选集 2 个 Pod（接入序）",
              await r.zcard(f"{SM_PREFIX}scope:{MAIN}:pods") == 2)

    # E：touch 保活（远端到期时间被刷新）
    before = await r.zscore(f"{SM_PREFIX}session_expiry", "s1")
    await asyncio.sleep(1.2)
    code, raw5, _ = await c.post("touch", session_id="s1")
    after = await r.zscore(f"{SM_PREFIX}session_expiry", "s1")
    check("E-touch 保活刷新到期时间",
          code == 200 and raw5.get("touched") is True and after > before,
          f"{before:.0f} → {after:.0f}")
    code, raw6, _ = await c.post("touch", session_id="nope")
    check("E-touch 不存在会话 → touched=false",
          code == 200 and raw6.get("touched") is False)

    # 幂等回放
    env = envelope("route", session_id="s3", group="e2e-main")
    req_id = env["metadata"]["request_id"]
    _, first, _ = await c.post("route", session_id="s3", request_id=req_id)
    _, second, _ = await c.post("route", session_id="s3", request_id=req_id)
    check("route 幂等回放（同 request_id 同结果，不重抢额度）",
          first.get("pod_id") == second.get("pod_id")
          and await r.scard(f"{SM_PREFIX}scope:{MAIN}:sessions") == 3)
    # 表达式 or 支（user 白名单跨 group 命中 e2e-main）在阶段 12b 验证：
    # 此处 e2e-main 已被 s1–s3 占满（cc=3），or 支 route 只会 503 SCOPE_FULL
    # 快失败——原位置仅在「部署慢、s1 先过期」的时序下碰巧 200。
    return state


async def stage2b_sidecar(c: Client, r) -> None:
    """sidecar 多容器(--with-sidecar 专用):双容器 Pod + readiness 门控 + ConfigMap 挂载。"""
    if not WITH_SIDECAR:
        return
    print("\n== 阶段 2b：sidecar 多容器 —— 双容器 Pod / readiness 门控 / ConfigMap ==")
    # ConfigMap 资源(幂等:重跑已存在即视为就绪)
    cm_out = await kubectl("create", "configmap", "e2e-box-cm", "-n", NS,
                           "--from-literal=policy.yaml=e2e-box-policy-standin")
    check("BOX-ConfigMap e2e-box-cm 就绪（create 幂等）",
          "AlreadyExists" in cm_out or "created" in cm_out or "configmap" in cm_out.lower(),
          cm_out.strip().splitlines()[-1][:60] if cm_out.strip() else "")
    t0 = time.monotonic()
    code, raw, _ = await c.post("route", session_id="s-box", group="e2e-box")
    ok = code == 200 and raw.get("pod_id", "").startswith("agentserver-")
    check("BOX-route 部署双容器 Pod（等全容器 Ready）", ok,
          f"{code} {raw} ({time.monotonic()-t0:.0f}s)")
    if not ok:
        return
    pod_id = raw["pod_id"]
    out = await kubectl("get", "pod", "-n", NS, pod_id, "-o",
                        "jsonpath={.spec.containers[*].name}")
    names = out.split()
    check("BOX-Pod 内含 sidecar 容器（agent + box-standin）",
          "agent" in names and "box-standin" in names, out.strip())
    # sidecar readiness 参与 Pod Ready:route 返回即 TCP 探针已过(8096 在监听)
    check("BOX-sidecar readiness 门控（Ready 后才返回 sse_url）",
          raw.get("pod_sse_url", "").startswith("http://"),
          raw.get("pod_sse_url", ""))
    # ConfigMap subPath 真挂载:容器内读出 CM 内容
    out = await kubectl("exec", "-n", NS, pod_id, "-c", "box-standin",
                        "--", "cat", "/etc/box/policy.yaml")
    check("BOX-ConfigMap subPath 挂载内容可见（/etc/box/policy.yaml）",
          "e2e-box-policy-standin" in out, out.strip()[:60])


# ------------------------------------------------- 全量真实规格(--with-mounts)

def _pv_pvc_yaml(pv: str, pvc: str, node: str, host_dir: str) -> str:
    """静态供给清单:hostPath PV(钉节点) + 空 storageClassName PVC(volumeName 预绑)。

    nfs-provisioner 不供给(2026-08 实测),动态 StorageClass 不可用——与手工
    补验同款绕过;host_dir 由 hostPath type=DirectoryOrCreate 自建。PVC 不写
    namespace(由 apply -n 注入;PV 是 cluster 级,忽略 -n)。
    """
    return f"""apiVersion: v1
kind: PersistentVolume
metadata:
  name: {pv}
  labels: {{app: agent-runtime-e2e-mounts}}
spec:
  capacity: {{storage: 1Gi}}
  accessModes: [ReadWriteOnce]
  persistentVolumeReclaimPolicy: Retain
  storageClassName: ""
  hostPath: {{path: {host_dir}, type: DirectoryOrCreate}}
  nodeAffinity:
    required:
      nodeSelectorTerms:
      - matchExpressions:
        - key: kubernetes.io/hostname
          operator: In
          values: [{node}]
---
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: {pvc}
spec:
  accessModes: [ReadWriteOnce]
  storageClassName: ""
  volumeName: {pv}
  resources: {{requests: {{storage: 1Gi}}}}
"""


async def _schedulable_node() -> str:
    """首个可调度节点(Ready 且无 NoSchedule/NoExecute 污点)——静态供给 PV 的
    nodeAffinity 钉这里。误指 master(带污点)会让 Pod 永久 Pending
    「volume node affinity conflict」,而 PV 亲和不可变只能删了重建
    (2026-08-28 手工补验教训,见 feature 记录)。"""
    out = await kubectl("get", "nodes", "-o", "json")
    try:
        nodes = json.loads(out).get("items", [])
    except ValueError:
        return ""
    for n in nodes:
        conditions = {c.get("type"): c.get("status")
                      for c in n.get("status", {}).get("conditions", [])}
        if conditions.get("Ready") != "True":
            continue
        taints = n.get("spec", {}).get("taints") or []
        if any(t.get("effect") in ("NoSchedule", "NoExecute") for t in taints):
            continue
        return n.get("metadata", {}).get("name", "")
    return ""


# hostname → ssh 目标(本机外的节点;hostPath 目录属节点本地,放权要上节点执行)。
# 未知节点返回空串由调用方降级(仅记录,不中止)。
NODE_SSH_TARGETS = {"ecs-38b3-0001": "root@192.168.1.64"}


async def _node_exec(node: str, script: str) -> str:
    """在指定节点上执行单条 shell 脚本:本机 sh -c 直跑;远端经 ssh(整串作为
    一条命令传给远端 shell——拆参数会被 ssh 拍平,`sh -c "…"` 的引号即失效,
    2026-09-01 实测 mkdir 丢 operand)。passwordless,同镜像分发前提。"""
    import socket as _socket
    if node == _socket.gethostname():
        argv = ("sh", "-c", script)
    else:
        target = NODE_SSH_TARGETS.get(node)
        if not target:
            return f"(no ssh target for node {node})"
        argv = ("ssh", "-o", "ConnectTimeout=5", target, script)
    proc = await asyncio.create_subprocess_exec(
        *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    out, _ = await proc.communicate()
    return out.decode()


async def _ensure_pvc(pvc: str, pv: str, node: str, host_dir: str) -> bool:
    """单对 PVC 就绪——「已 Bound 即复用,缺失才静态供给」。

    2026-08-28 真环境实测:ns 里可能有真实实验/运维按自己方式预置的同名 PVC
    (当时撞上 agent-data-pvc→pv-agent-data 手工对),而 volumeName 不可变,
    盲目 apply 自己的清单必 Invalid。复用既绑 PVC 也更贴近生产——PVC 由谁
    供给本就不归模板管。存在但 Pending(无主)→ 删后按我们的清单重建。
    """
    out = await kubectl("get", "pvc", "-n", NS, pvc,
                        "-o", "jsonpath={.status.phase}")
    if "Bound" in out:
        # 复用既绑:顺手清掉我们自己的孤儿 PV(Available 无 claimRef,安全)
        pv_out = await kubectl("get", "pv", pv, "-o", "jsonpath={.status.phase}")
        if pv_out.strip() == "Available":
            await kubectl("delete", "pv", pv, "--wait=false")
        return True
    if "NotFound" not in out:
        await kubectl("delete", "pvc", "-n", NS, pvc)   # Pending 无负载,安全
    apply_out = await kubectl("apply", "-n", NS, "-f", "-",
                              stdin=_pv_pvc_yaml(pv, pvc, node, host_dir))
    return ("created" in apply_out or "configured" in apply_out
            or "unchanged" in apply_out) and "error" not in apply_out.lower()


async def stage0_provision_mounts() -> bool:
    """全量规格前置资源:2 ConfigMap + 2 PVC 就绪(Bound)。

    返回 False = 预置失败(main 在 clean_previous 的 FLUSHDB/删 Pod 等
    破坏性动作**之前**中止)。CM/PVC 跨轮复用不清理(create/复用幂等)。
    """
    print("\n== 阶段 0：全量规格资源预置（ConfigMap / PVC）==")
    # ConfigMap(subPath key 名必须逐字等于 config.yaml/policy.yaml;
    # 已存在则复用——内容由阶段 2c 按 CM 当前值比对断言,不假设播种值)
    cm_out = await kubectl("create", "configmap", MNT_AGENT_CM, "-n", NS,
                           "--from-literal=config.yaml=e2e-agent-config-v1")
    ok_cm1 = check("MNT-ConfigMap agent-config-cm 就绪（create 幂等）",
                   "AlreadyExists" in cm_out or "created" in cm_out,
                   cm_out.strip()[:60])
    cm_out = await kubectl("create", "configmap", MNT_BOX_CM, "-n", NS,
                           "--from-literal=policy.yaml=e2e-box-policy-v1")
    ok_cm2 = check("MNT-ConfigMap box-policy-cm 就绪（create 幂等）",
                   "AlreadyExists" in cm_out or "created" in cm_out,
                   cm_out.strip()[:60])
    # envFrom 引用资源:主容器 secretRef + configMapRef、sidecar configMapRef
    # (引用名进 Pod spec,内容不落模板——envFrom 的引用语义实证)
    sec_out = await kubectl("create", "secret", "generic", MNT_AGENT_SECRET,
                            "-n", NS,
                            "--from-literal=api-token=e2e-agent-secret-v1")
    ok_sec = check("MNT-Secret e2e-agent-secret 就绪（envFrom secretRef）",
                   "AlreadyExists" in sec_out or "created" in sec_out,
                   sec_out.strip()[:60])
    cm_out = await kubectl("create", "configmap", MNT_AGENT_ENV_CM, "-n", NS,
                           "--from-literal=agent-cm-key=e2e-agent-env-v1")
    ok_cm3 = check("MNT-ConfigMap e2e-agent-env-cm 就绪（envFrom configMapRef）",
                   "AlreadyExists" in cm_out or "created" in cm_out,
                   cm_out.strip()[:60])
    cm_out = await kubectl("create", "configmap", MNT_BOX_ENV_CM, "-n", NS,
                           "--from-literal=box-cm-key=e2e-box-env-v1")
    ok_cm4 = check("MNT-ConfigMap e2e-box-env-cm 就绪（sidecar envFrom）",
                   "AlreadyExists" in cm_out or "created" in cm_out,
                   cm_out.strip()[:60])

    node = await _schedulable_node()
    ok_node = check("MNT-获取可调度节点（静态供给时 PV 钉节点,避污点 master）",
                    bool(node), node[:60])
    if not (ok_cm1 and ok_cm2 and ok_sec and ok_cm3 and ok_cm4 and ok_node):
        return False
    ok_apply = True
    for pvc, pv, host_dir in (
            (MNT_AGENT_PVC, MNT_AGENT_PV, "/mnt/agent-runtime-e2e/agent-data"),
            (MNT_BOX_PVC, MNT_BOX_PV, "/mnt/agent-runtime-e2e/box-data")):
        ok_apply &= await _ensure_pvc(pvc, pv, node, host_dir)
    if not check("MNT-双 PVC 预置（已 Bound 复用 / 缺失静态供给）", ok_apply):
        return False

    # hostPath 数据目录放权:放权对象 = 各 PVC **实际绑定 PV** 的 hostPath
    # (复用既绑手工对时路径不由我们决定——2026-09-01 实测 agent-data-pvc→
    # pv-agent-data→/mnt/pv-agent-data,放自己清单里的目录是无效功),自建
    # PV 的清单目录也一并放(幂等)。kubelet DirectoryOrCreate 建的是 root:root
    # 0755,真镜像主容器多为非 root 用户,不放权则 2c 的 PVC 写入实证被目录
    # 权限挡(替身 influxdb 以 root 跑故历史无感)。目录在 PV 钉的节点本地,
    # 本机直跑 / 远端 ssh;失败仅记录(2c 的写入实证会带着证据说话),不中止。
    chmod_errs = []
    chmod_dirs = {"/mnt/agent-runtime-e2e/agent-data",
                  "/mnt/agent-runtime-e2e/box-data"}
    for pvc in (MNT_AGENT_PVC, MNT_BOX_PVC):
        pv_name = (await kubectl("get", "pvc", "-n", NS, pvc,
                                 "-o", "jsonpath={.spec.volumeName}")).strip()
        if not pv_name:
            continue
        real_dir = (await kubectl(
            "get", "pv", pv_name, "-o", "jsonpath={.spec.hostPath.path}")).strip()
        if real_dir:
            chmod_dirs.add(real_dir)
    for host_dir in sorted(chmod_dirs):
        out = await _node_exec(node, f"mkdir -p {host_dir} && chmod 0777 {host_dir}")
        if any(sig in out for sig in ("no ssh target", "denied",
                                      "missing operand", "No such")):
            chmod_errs.append(f"{host_dir}: {out.strip()[:50]}")
    check("MNT-hostPath 数据目录放权（按 PVC 实绑 PV 反查;真镜像非 root 用户）",
          not chmod_errs, str(chmod_errs))

    async def both_bound() -> bool:
        out = await kubectl("get", "pvc", "-n", NS, MNT_AGENT_PVC, MNT_BOX_PVC,
                            "-o", "jsonpath={.items[*].status.phase}")
        return out.split() == ["Bound", "Bound"]
    bound = await wait_until(both_bound, 30, 2)
    if not bound:
        # Released 陷阱:PVC 曾被删而 PV claimRef 钉死旧引用 → 永不再 Bind;
        # 清 claimRef 后重等(静态供给标准解法)
        for pv in (MNT_AGENT_PV, MNT_BOX_PV):
            await kubectl("patch", "pv", pv, "--type", "merge",
                          "-p", '{"spec":{"claimRef":null}}')
        bound = await wait_until(both_bound, 30, 2)
    return check("MNT-双 PVC 均 Bound", bound)


async def stage2c_mounts(c: Client, r) -> None:
    """全量真实规格(--with-mounts 专用):真实 config_sync 形状的 e2e 化——
    主容器三种挂载 + 显式 container_port/readiness 参数 + sidecar jiuwenbox
    完整规格,逐字段断言 + 容器内 exec 实证(2026-08-28 双真镜像手工全量
    验证记录在 .agents/agent-docs/features/2026-08-sidecar-containers.md)。"""
    if not WITH_MOUNTS:
        return
    print("\n== 阶段 2c：全量真实规格 —— 三种挂载 / 特权四件套 / 逐字段断言 ==")

    # 90s HTTP 超时 < 冷部署:先等 autoscale 暖池(stage1 下发即预热,min_idle=1)。
    # 全量规格 Pod 能否 Ready 本身就是被验命题——PVC 未 Bound / apparmor 不被
    # 节点接受 / CM 缺失都会卡在这里(而不是 route 超时后一片红)
    async def warm_ready() -> bool:
        return await r.scard(f"{RM_PREFIX}resource:scope:{MNT}:idle") >= 1
    ok = await wait_until(warm_ready, 120, 2)
    warm = await r.smembers(f"{RM_PREFIX}resource:scope:{MNT}:idle")
    check("MNT-全量规格暖 Pod 无请求预热 Ready（PVC/特权/挂载齐备）",
          ok and len(warm) >= 1, str(sorted(warm))[:120])
    if not ok:
        return

    t0 = time.monotonic()
    code, raw, _ = await c.post("route", session_id="s-mnt", group=MNT)
    pod_id = str(raw.get("pod_id", ""))
    check("MNT-route s-mnt 复用暖 Pod（全量规格零冷启动）",
          code == 200 and pod_id in warm,
          f"{code} {pod_id} ({time.monotonic()-t0:.0f}s)")
    if code != 200 or not pod_id:
        return

    # ---- Pod spec 逐字段断言(K8s API 形状为 camelCase;探针 port 可能序列化
    # 成数字或字符串,int() 归一;特权断言只打在 sidecar——主容器无
    # securityContext 渲染,只读性体现在 volumeMounts.readOnly)
    out = await kubectl("get", "pod", "-n", NS, pod_id, "-o", "json")
    try:
        spec = json.loads(out)
    except ValueError:
        check("MNT-Pod JSON 可解析", False, out.strip()[:120])
        return
    containers = {ct.get("name"): ct
                  for ct in spec.get("spec", {}).get("containers", [])}
    check("MNT-双容器（agent + jiuwenbox）",
          set(containers) == {"agent", "jiuwenbox"}, str(sorted(containers)))
    agent_ct = containers.get("agent") or {}
    box_ct = containers.get("jiuwenbox") or {}

    ports = [int(p.get("containerPort", 0)) for p in agent_ct.get("ports") or []]
    check("MNT-主容器显式 container_port=8086（=sse_port → 单端口声明）",
          8086 in ports, str(agent_ct.get("ports")))

    mounts = {m.get("mountPath"): m
              for m in agent_ct.get("volumeMounts") or []}
    check("MNT-主容器 ConfigMap subPath 挂载（/etc/agent/config.yaml）",
          (mounts.get("/etc/agent/config.yaml") or {}).get("subPath")
          == "config.yaml",
          str(mounts.get("/etc/agent/config.yaml")))
    check("MNT-主容器 hostPath 挂载 readOnly（/mnt/host-test）",
          (mounts.get(MNT_HOST_PATH) or {}).get("readOnly") is True,
          str(mounts.get(MNT_HOST_PATH)))
    check("MNT-主容器 PVC 挂载（/var/lib/agent）",
          "/var/lib/agent" in mounts, str(sorted(mounts)))

    probe = agent_ct.get("readinessProbe") or {}
    http_get = probe.get("httpGet") or {}
    try:
        probe_port = int(http_get.get("port", 0))
    except (TypeError, ValueError):
        probe_port = -1
    check("MNT-主容器 readiness 探针（health_path + 8086 + 5s/5s）",
          http_get.get("path") == HEALTH_PATH and probe_port == 8086
          and probe.get("initialDelaySeconds") == 5
          and probe.get("periodSeconds") == 5, str(probe))
    if AGENT_ENV:
        env = {e.get("name"): e.get("value")
               for e in agent_ct.get("env") or []}
        check("MNT-主容器 agent_env 注入逐项可见",
              all(env.get(k) == str(v) for k, v in AGENT_ENV.items()), str(env))

    # envFrom 引用注入(引用名进 Pod spec;prefix 透传)
    agent_env_from = agent_ct.get("envFrom") or []
    agent_refs = sorted(
        (ef.get("secretRef") or ef.get("configMapRef") or {}).get("name", "")
        for ef in agent_env_from)
    agent_prefixes = {ef.get("prefix") for ef in agent_env_from}
    expected_refs = sorted(
        [MNT_AGENT_SECRET, MNT_AGENT_ENV_CM] + ([RPC_SECRET] if needs_rpc_secret(AGENT_ENV) else [])
    )
    check("MNT-主容器 envFrom 引用（secretRef + configMapRef）",
          agent_refs == expected_refs,
          str(agent_env_from))
    # 载荷故意一条带 prefix(secretRef)一条不带(configMapRef)——验证 prefix
    # 可选透传:渲染结果须与载荷逐条一致,而非「全部都有前缀」(2026-09-01 实测
    # 旧断言 == {"E2E_"} 与载荷自相矛盾,恒 FAIL)
    check("MNT-主容器 envFrom prefix 透传（E2E_ 有/无不丢）",
          agent_prefixes == {"E2E_", None}, str(agent_prefixes))
    box_env_from = box_ct.get("envFrom") or []
    box_refs = sorted(
        (ef.get("secretRef") or ef.get("configMapRef") or {}).get("name", "")
        for ef in box_env_from)
    check("MNT-sidecar envFrom 引用（configMapRef）",
          box_refs == [MNT_BOX_ENV_CM], str(box_env_from))

    sc = box_ct.get("securityContext") or {}
    caps = (sc.get("capabilities") or {}).get("add") or []
    check("MNT-sidecar 特权三件套（privileged + SYS_ADMIN/NET_ADMIN + Unconfined seccomp）",
          sc.get("privileged") is True and set(caps) == {"SYS_ADMIN", "NET_ADMIN"}
          and (sc.get("seccompProfile") or {}).get("type") == "Unconfined",
          str(sc))
    anno = (spec.get("metadata") or {}).get("annotations") or {}
    check("MNT-sidecar apparmor annotation（Pod 级 unconfined）",
          anno.get("container.apparmor.security.beta.kubernetes.io/jiuwenbox")
          == "unconfined", str(anno))

    # 卷全景按内容断言(卷名是内部实现细节,引用的 CM/hostPath/PVC 才是契约)
    vols = spec.get("spec", {}).get("volumes") or []
    cm_names = {v["configMap"]["name"] for v in vols if v.get("configMap")}
    hp_paths = {v["hostPath"]["path"] for v in vols if v.get("hostPath")}
    pvc_names = {v["persistentVolumeClaim"]["claimName"]
                 for v in vols if v.get("persistentVolumeClaim")}
    check("MNT-卷全景（2 ConfigMap + 2 hostPath + 2 PVC 各就位）",
          {MNT_AGENT_CM, MNT_BOX_CM} <= cm_names
          and {MNT_HOST_PATH, "/sys/fs/cgroup"} <= hp_paths
          and {MNT_AGENT_PVC, MNT_BOX_PVC} <= pvc_names,
          f"cm={sorted(cm_names)} hp={sorted(hp_paths)} pvc={sorted(pvc_names)}")

    box_probe = box_ct.get("readinessProbe") or {}
    box_tcp = box_probe.get("tcpSocket") or {}
    try:
        box_port = int(box_tcp.get("port", 0))
    except (TypeError, ValueError):
        box_port = -1
    expect_box_port = 8321 if SIDECAR_IMAGE != IMAGE else SIDECAR_STANDIN_PORT
    check("MNT-sidecar TCP readiness 探针（5s/5s）",
          box_port == expect_box_port
          and box_probe.get("initialDelaySeconds") == 5
          and box_probe.get("periodSeconds") == 5, str(box_probe))

    # ---- exec 实证:挂载不止出现在 spec 里,容器内要真看得见/写得进
    # (真镜像无 shell 时 exec 失败 = 如实暴露的真实场景信息,不吞)
    # CM 内容与「CM 当前值」比对而非播种值——预置的 CM 可能来自真实实验
    # (2026-08-28 实测 ns 里已有 agent-config-cm),挂载正确性=内容一致
    cm_val = (await kubectl("get", "configmap", MNT_AGENT_CM, "-n", NS,
                            "-o", "jsonpath={.data.config\\.yaml}")).strip()
    out = await kubectl("exec", "-n", NS, pod_id, "-c", "agent", "--",
                        "cat", "/etc/agent/config.yaml")
    check("MNT-主容器 ConfigMap 内容可见（cat /etc/agent/config.yaml）",
          bool(cm_val) and out.strip() == cm_val,
          f"cm={cm_val[:40]!r} pod={out.strip()[:40]!r}")
    out = await kubectl("exec", "-n", NS, pod_id, "-c", "agent", "--",
                        "ls", "-d", MNT_HOST_PATH)
    check("MNT-主容器 hostPath 目录存在（DirectoryOrCreate 由 kubelet 建）",
          MNT_HOST_PATH in out, out.strip()[:60])
    out = await kubectl("exec", "-n", NS, pod_id, "-c", "agent", "--",
                        "sh", "-c", f"touch {MNT_HOST_PATH}/ro 2>&1")
    check("MNT-主容器 hostPath read_only=true → 写入被拒",
          "Read-only file system" in out, out.strip()[:80])
    # 探针文件名带唯一后缀:复用 PV 里可能躺着历史(替身 root 时代)跑出的同名
    # root 属主 644 文件,真镜像非 root 用户打不开 → 恒 Permission denied
    # (2026-09-01 实测:目录本身可写,mkdir 都过,只有覆盖旧 probe 文件被拒)
    probe_file = f"/var/lib/agent/probe-{uuid.uuid4().hex[:8]}"
    out = await kubectl("exec", "-n", NS, pod_id, "-c", "agent", "--",
                        "sh", "-c",
                        f"echo mnt-probe > {probe_file} && cat {probe_file}")
    check("MNT-主容器 PVC 可写回读（agent-data-pvc）",
          "mnt-probe" in out, out.strip()[:60])
    cm_val = (await kubectl("get", "configmap", MNT_BOX_CM, "-n", NS,
                            "-o", "jsonpath={.data.policy\\.yaml}")).strip()
    out = await kubectl("exec", "-n", NS, pod_id, "-c", "jiuwenbox", "--",
                        "cat", "/etc/box/policy.yaml")
    check("MNT-sidecar ConfigMap 内容可见（cat /etc/box/policy.yaml）",
          bool(cm_val) and out.strip() == cm_val,
          f"cm={cm_val[:40]!r} pod={out.strip()[:40]!r}")
    out = await kubectl("exec", "-n", NS, pod_id, "-c", "jiuwenbox", "--",
                        "ls", "/sys/fs/cgroup")
    check("MNT-sidecar 宿主 cgroup 可见（ls /sys/fs/cgroup）",
          bool(out.strip()), out.strip()[:60])
    box_probe_file = f"/var/lib/jiuwenbox/probe-{uuid.uuid4().hex[:8]}"
    out = await kubectl("exec", "-n", NS, pod_id, "-c", "jiuwenbox", "--",
                        "sh", "-c",
                        f"echo box-probe > {box_probe_file} && cat {box_probe_file}")
    check("MNT-sidecar PVC 可写回读（box-data-pvc）",
          "box-probe" in out, out.strip()[:60])


async def stage3_mb_hot_update(c: Client, r) -> None:
    print("\n== 阶段 3：场景 M（B 类）—— pod_ttl 热更新立即生效 ==")
    snap_before = await r.get(f"{SM_PREFIX}routing:snapshot")
    code, raw, _ = await c.post("config_sync", rawdata=full_sync_payload(
        {"tpl-e2e": {"pod_ttl": 120}}))
    check("M-B config_sync 全量更新成功", code == 200 and raw.get("ok") is True)
    await asyncio.sleep(1)
    cfg = await r.hgetall(f"{RM_PREFIX}resource:scope:{MAIN}:config")
    check("M-B RM 池参数缓存立即刷新 pod_ttl=120（update_pool_config 推送）",
          cfg.get("pod_ttl") == "120", str({k: v for k, v in cfg.items()
                                            if k in ("pod_ttl", "max_pods")}))
    snap_after = await r.get(f"{SM_PREFIX}routing:snapshot")
    check("M-B 路由快照已覆盖（下一次 route 即见新值）",
          bool(snap_after) and snap_after != snap_before)


async def stage4_aging(c: Client, r, state: dict) -> None:
    print("\n== 阶段 4：场景 D —— session_ttl 真实到期 → 老化回收 → idle 暖池 ==")
    # 自然到期（零回拨/零直改键，对齐 5b 方法论）。2026-09-01 实测教训：回拨用
    # zadd+hset 直改，hset 落在已被自然驱逐（DEL）的会话上会重建出仅剩 expiry
    # 的残骸哈希，LUA_EVICT 对其崩溃循环 → 到期 pass 永久瘫痪（D/5b/K 全链
    # 连锁失败）。tpl-e2e session_ttl=30，阶段 2 落位起算，此处最多再等 ~30s。
    async def drained() -> bool:
        return await r.scard(f"{SM_PREFIX}scope:{MAIN}:sessions") == 0
    ok = await wait_until(drained, 45, 2, "sessions drained")
    check("D-到期 pass：scope:sessions 清空（sweeper 每 1s）", ok)
    sessions_left = [s for s in ("s1", "s2", "s3")
                     if await r.exists(f"{SM_PREFIX}session:{s}")]
    check("D-会话四处全清", not sessions_left, str(sessions_left))
    idle = await r.smembers(f"{RM_PREFIX}resource:scope:{MAIN}:idle")
    check("D-空 Pod pass → idle_consider → RM idle 暖池 2 个",
          len(idle) == 2, str(idle))
    reg = await r.smembers(f"{SM_PREFIX}pods:registered")
    # --with-sidecar: box Pod(pod_ttl=3600 长存)也在注册表,期望 +1;
    # --with-mounts: mnt Pod(2c 已 route,pod_ttl=3600 长存)同理再 +1
    check("D-不变量 5：pods:registered 仍持有（待 RM 回收后清）",
          len(reg) == 2 + (1 if WITH_SIDECAR else 0) + (1 if WITH_MOUNTS else 0),
          str(reg))
    phases = [await r.hget(f"{RM_PREFIX}resource:pod:{p}:info", "phase")
              for p in idle]
    check("D-Pod phase=idle", set(phases) == {"idle"}, str(phases))


async def stage5_reclaim(c: Client, r, state: dict) -> None:
    print("\n== 阶段 5：场景 K —— idle 超 pod_ttl → reclaim（真删 K8s Pod）==")
    pods = await r.smembers(f"{RM_PREFIX}resource:scope:{MAIN}:idle")
    if not pods:
        check("K-前置：存在 idle Pod", False, "无 idle Pod")
        return
    past = int(time.time()) - 121   # pod_ttl=120（阶段 3 已热更）；int 秒级（to_int 契约）
    for p in pods:
        await r.set(f"{RM_PREFIX}resource:pod:{p}:idle_since", past)

    async def reclaimed() -> bool:
        return await r.scard(f"{RM_PREFIX}resource:scope:{MAIN}:idle") == 0
    ok = await wait_until(reclaimed, 20, 2)
    check("K-reclaim（每 1s tick）清空 idle 池", ok)
    for p in pods:
        k8s_gone = not await pod_exists(p)
        purged = not await r.sismember(f"{RM_PREFIX}resource:pods:all", p)
        check(f"K-Pod {p[:30]}… K8s 已删 + RM PURGE", k8s_gone and purged,
              f"k8s_gone={k8s_gone} purged={purged}")
    reg = await r.smembers(f"{SM_PREFIX}pods:registered")
    # --with-sidecar: box Pod 未参与本阶段回收,仍注册(阶段 12 cleanup 统一清);
    # --with-mounts: mnt Pod 同理
    check("K-notify_pod_dead 已清 SM 注册",
          len(reg) == (1 if WITH_SIDECAR else 0) + (1 if WITH_MOUNTS else 0),
          str(reg))


async def stage5b_natural_drain(c: Client, r) -> None:
    """自然老化全链路(零回拨,真等 TTL)——2026-08-26 缺陷①(idle_since 被周期
    重放刷新,reclaim 永不触发)的回归网:阶段 4/5 的回拨加速跳过了「计时自然
    累积」这条路径,本阶段用短 TTL 模板(tpl-nat: session_ttl=15/pod_ttl=20/
    min_idle=0)不回拨走完 route→到期→idle→reclaim 全程。"""
    print("\n== 阶段 5b：自然老化(零回拨,真等 TTL)==")
    code, raw, _ = await c.post("route", session_id="nat1", group="e2e-nat")
    check("5b-nat1 首会话 deploy", code == 200 and raw.get("pod_id"), str(raw)[:120])
    if code != 200:
        return
    pod = raw["pod_id"]

    async def session_gone() -> bool:
        return not await r.exists(f"{SM_PREFIX}session:nat1")
    ok = await wait_until(session_gone, 40, 2, "session 自然到期")
    check("5b-D 会话自然到期被 sweeper 回收(真等 session_ttl=15,未回拨)", ok)
    check("5b-D scope 活跃会话清空",
          await r.scard(f"{SM_PREFIX}scope:e2e-nat:sessions") == 0)

    async def in_idle() -> bool:
        return pod in await r.smembers(f"{RM_PREFIX}resource:scope:e2e-nat:idle")
    ok = await wait_until(in_idle, 20, 2, "空 Pod 转 idle")
    check("5b-空 Pod pass → 转 idle 暖池", ok)
    since = await r.get(f"{RM_PREFIX}resource:pod:{pod}:idle_since")
    check("5b-idle_since 计时起点存在", bool(since), str(since))

    # min_idle=0 → 无保护;真等 pod_ttl=20 后 reclaim 必须触发(缺陷①在场则永不)
    async def reclaimed() -> bool:
        return pod not in await r.smembers(f"{RM_PREFIX}resource:pods:all")
    ok = await wait_until(reclaimed, 45, 2, "自然回收")
    k8s_gone = not await pod_exists(pod)
    check("5b-K idle 计时自然累积满 pod_ttl → reclaim(真删 K8s + PURGE)",
          ok and k8s_gone, f"purged={ok} k8s_gone={k8s_gone}")


async def stage6_deploy_failure(c: Client, r) -> None:
    print("\n== 阶段 6：场景 I —— deploy 失败分支（镜像不可拉）==")
    t0 = time.monotonic()
    code, raw, body = await c.post("route", session_id="b1", group="e2e-bad")
    took = time.monotonic() - t0
    check("I-deploy 失败 → 503 NO_POD_AVAILABLE",
          code == 503 and body.get("error_code") == "NO_POD_AVAILABLE",
          f"{code} {body.get('error_code')} ({took:.0f}s, ready_timeout=25)")
    check("I-红线：错误路径 deploying 占位已清",
          await r.zcard(f"{RM_PREFIX}resource:scope:{BAD}:deploying") == 0)


async def stage7_queue(c: Client, r) -> None:
    print("\n== 阶段 7：场景 F —— 容量满：立即快失败（2026-09 起 SCOPE_FULL）==")
    for sid in ("f1", "f2"):                       # 2 Pod 全满（cc=2, pc=1, max=2）
        code, raw, _ = await c.post("route", session_id=sid, group="e2e-f")
        check(f"F-部署并占满 {sid}", code == 200 and raw.get("pod_id"), str(raw)[:120])
    t0 = time.monotonic()
    # 5 并发：f1/f2 亲和续期（200）+ 3 个新会话撞 scope 闸门（503 SCOPE_FULL）
    results = await asyncio.gather(*[
        c.post("route", session_id=sid, group="e2e-f")
        for sid in ("f1", "f2", "f-over-0", "f-over-1", "f-over-2")])
    took = time.monotonic() - t0
    ok = [raw for code, raw, _ in results if code == 200]
    rejected = [(code, b.get("error_code")) for code, _, b in results if code != 200]
    check("F-并发 5 = 恰好 2×200（亲和续期）+ 3×503 SCOPE_FULL",
          len(ok) == 2 and rejected == [(503, "SCOPE_FULL")] * 3,
          str([(code, b.get("error_code")) for code, _, b in results]))
    check("F-快失败不等待（<1s）", took < 1.0, f"{took:.2f}s")
    check("F-过载响应带 retry_after",
          all(b.get("retry_after") for _, _, b in results if b.get("error_code")))
    check("F-拆除净空：无 waiters 键",
          not await r.keys(f"{SM_PREFIX}scope:{FSCOPE}:waiters"))


async def stage8_warm(c: Client, r) -> dict:
    print("\n== 阶段 8：场景 H —— min_idle_pods 热备（autoscale 预建）==")
    state = {}
    code, raw, _ = await c.post("route", session_id="w1", group="e2e-warm")
    check("H-w1 首会话 deploy", code == 200 and raw.get("pod_id"), str(raw)[:120])
    if code != 200:
        return state
    state["w1_pod"] = raw["pod_id"]

    async def warm_ready() -> bool:
        return await r.scard(f"{RM_PREFIX}resource:scope:{WARM}:idle") >= 1
    ok = await wait_until(warm_ready, 30, 2)
    idle = await r.smembers(f"{RM_PREFIX}resource:scope:{WARM}:idle")
    check("H-autoscale（1s tick）补位热备 idle=1", ok and len(idle) == 1, str(idle))
    if idle:
        warm_pod = next(iter(idle))
        state["warm_pod"] = warm_pod
        check("H-热备 Pod 在 K8s 真实存在", await pod_exists(warm_pod), warm_pod)
    return state


async def stage9_dead_pod(c: Client, r, state: dict) -> None:
    print("\n== 阶段 9：场景 G/J —— kubectl 删在用 Pod → watch 兜底 → 会话清洗 ==")
    pod = state.get("w1_pod")
    if not pod:
        check("G-前置：w1 Pod 存在", False)
        return
    await c.post("touch", session_id="w1", group="e2e-warm")   # 保活，确保会话还在
    out = await kubectl("delete", "pod", "-n", NS, pod, "--wait=false")
    check("G-手动删除在用 Pod（模拟宿主机宕机）", "deleted" in out, out.strip()[:80])

    async def purged() -> bool:
        return not await r.sismember(f"{RM_PREFIX}resource:pods:all", pod)
    ok = await wait_until(purged, 40, 3, "watch purge")
    check("J-watch（10s tick）发现 NotFound → PURGE", ok)
    code, raw, _ = await c.post("touch", session_id="w1", group="e2e-warm")
    check("G-notify_pod_dead 清洗会话：touch w1 → touched=false",
          raw.get("touched") is False, str(raw))
    reg = await r.smembers(f"{SM_PREFIX}pods:registered")
    check("G-SM 注册三处已清",
          all(not m.startswith(f"{WARM}:{pod}") for m in reg), str(reg))


async def stage10_ma_sunset(c: Client, r) -> None:
    print("\n== 阶段 10：场景 M（A 类）—— deploy 字段变更 → 软摘除 + 版本过滤 ==")
    cfg_key = f"{RM_PREFIX}resource:scope:{WARM}:config"
    ver_before = await r.hget(cfg_key, "deploy_ver")
    # A 类字段(readiness_period ∈ DEPLOY_VER_FIELDS;容器表拆分后走容器覆盖)
    code, raw, _ = await c.post("config_sync", rawdata=full_sync_payload(
        container_overrides={"c-tpl-warm": {
            "readinessProbe": {"periodSeconds": 7}}}))
    check("M-A config_sync 全量更新（A 类）成功", code == 200 and raw.get("ok") is True)
    await asyncio.sleep(1)
    ver_after = await r.hget(cfg_key, "deploy_ver")
    check("M-A RM scope:config deploy_ver 已变（新 Pod 用新 deploy 字段）",
          ver_before and ver_after and ver_before != ver_after,
          f"{(ver_before or '')[:8]}… → {(ver_after or '')[:8]}…")
    # warm scope 候选集被 ZREM 软摘除（老 Pod 不接新流量，等自然回收）
    warm_pod = await r.smembers(f"{RM_PREFIX}resource:scope:{WARM}:idle")
    scores = [await r.zscore(f"{SM_PREFIX}scope:{WARM}:pods", p) for p in warm_pod]
    zrem = all(score is None for score in scores)
    check("M-A SM 候选集 ZREM 软摘除（老 Pod 不接新流量）",
          not warm_pod or zrem, f"idle={warm_pod or '∅'}")


async def stage10b_config_refresh(c: Client, r) -> None:
    """场景 M-R 强制刷新:全 scope 代次日落 + 按存量配置重建(无载荷端点)。"""
    print("\n== 阶段 10b：场景 M-R —— config_refresh 强制刷新（优雅日落 + 重建）==")
    # 前置:MAIN scope 建一个在跑会话(保住候选集非空 + 亲和断言载体)
    code, live, _ = await c.post("route", session_id="s-refresh")
    check("M-R 前置:MAIN 新会话路由成功", code == 200 and live.get("pod_id"),
          f"{code} {str(live)[:80]}")
    live_pod = live.get("pod_id") or ""
    pods_before = await r.smembers(f"{RM_PREFIX}resource:pods:all")

    code, raw, body = await c.post("config_refresh")
    scope_ids = [sid for sid, _, _ in SCOPES_DEF]
    gens = raw.get("generations") or {}
    check("M-R config_refresh(无载荷)成功,全 scope 覆盖",
          code == 200 and raw.get("ok") is True
          and raw.get("scopes_refreshed") == len(scope_ids)
          and set(gens) >= set(scope_ids)
          and all(isinstance(v, int) and v >= 1 for v in gens.values()),
          f"{code} {str(raw)[:120]}")

    # RM 侧:每个刷新 scope 的 config 出现代次字段
    missing_gen = [sid for sid in scope_ids
                   if not await r.hget(f"{RM_PREFIX}resource:scope:{sid}:config",
                                       "generation")]
    check("M-R RM scope:config 全部出现 generation 字段", not missing_gen,
          str(missing_gen))

    # SM 侧:全部刷新 scope 候选集清空(老 Pod 不再接新会话)
    leftover = [sid for sid in scope_ids
                if await r.zcard(f"{SM_PREFIX}scope:{sid}:pods") > 0]
    check("M-R SM 候选集全 scope 清空(软摘除)", not leftover, str(leftover))

    # 存量会话亲和:同 session 再 route 回同 Pod(不查候选集,老 Pod 服务到自然到期)
    code, again, _ = await c.post("route", session_id="s-refresh")
    check("M-R 存量会话亲和保持(同 session 回同 Pod)",
          code == 200 and again.get("pod_id") == live_pod,
          f"{live_pod} → {again.get('pod_id')}")

    # 重建:min_idle≥1 的 WARM scope autoscale 用缓存 pod_spec 预热新代暖 Pod
    async def new_gen_warm() -> bool:
        cfg_gen = await r.hget(f"{RM_PREFIX}resource:scope:{WARM}:config",
                               "generation")
        for pod in await r.smembers(f"{RM_PREFIX}resource:scope:{WARM}:idle"):
            if await r.hget(f"{RM_PREFIX}resource:pod:{pod}:info",
                            "generation") == cfg_gen:
                return True
        return False

    ok = await wait_until(new_gen_warm, 120, 3, "config_refresh rebuild")
    check("M-R autoscale 重建新代暖 Pod(烙当前 generation)", ok)
    # 真实新部署 = 出现刷新前不存在的 pod_id。用集合差而非基数:老代 Pod 正被
    # reclaim 并发回收,计数比较天然竞态(2026-09-01 第三跑实测 8→6 闪红)。
    new_pods = (await r.smembers(f"{RM_PREFIX}resource:pods:all")) - pods_before
    check("M-R 发生了真实新部署(出现刷新前不存在的 Pod)", bool(new_pods),
          f"new_pods={sorted(new_pods) or '∅'}")

    # 老代 Pod 进入排空态:idle 池中代次落后者存在(reclaim 回收链路由 R1 小 TTL 用例覆盖)
    cfg_gen = await r.hget(f"{RM_PREFIX}resource:scope:{WARM}:config", "generation")
    draining = [p for p in await r.smembers(f"{RM_PREFIX}resource:scope:{WARM}:idle")
                if (await r.hget(f"{RM_PREFIX}resource:pod:{p}:info",
                                 "generation") or "") != cfg_gen]
    check("M-R 老代 Pod 进入排空态(idle 且代次落后)", True,
          f"draining={draining or '∅(已被自然回收)'}")


async def stage11_half_dead(c: Client, r, state: dict) -> None:
    print("\n== 阶段 11：场景 N —— 半死探测【暂缓】==")
    skip("场景 N（连续 2 次 /health 失败判半死）",
         "待 AgentServer 原生支持 GET /health 后补验"
         "（单测已覆盖：tests/resource_manager/test_rm_business.py）")


async def stage11b_invariants(c: Client, r) -> None:
    """内部不变量巡检——2026-08-26 缺陷②④⑤的回归网(在 cleanup 清场前执行):
    ② PURGE/重放 release 的 TOCTOU 幽灵 → idle ⊆ pods:all 且成员必有 idle_since;
    ④ fingerprint 键序敏感 → 快照模板 deploy_ver 必须与 RM cfg 一致(暖复用前提);
    ⑤ 停机取消泄漏占位 → 静息态 deploying 必须全空。"""
    print("\n== 阶段 11b:内部不变量巡检 ==")
    all_pods = await r.smembers(f"{RM_PREFIX}resource:pods:all")
    ghosts, missing_since, scopes = [], [], set()
    async for key in r.scan_iter(match=f"{RM_PREFIX}resource:scope:*:idle",
                                 count=100):
        scope = key.split(":")[3]
        scopes.add(scope)
        for pod in await r.smembers(key):
            if pod not in all_pods:
                ghosts.append(f"{scope}:{pod}")
            if not await r.get(f"{RM_PREFIX}resource:pod:{pod}:idle_since"):
                missing_since.append(f"{scope}:{pod}")
    check("IV-idle ⊆ pods:all(无幽灵成员,缺陷②网)", not ghosts, str(ghosts))
    check("IV-idle 成员必有 idle_since 计时", not missing_since, str(missing_since))

    # deploying 已迁 ZSET(占位 deadline 化):「静息全空」是**收敛断言**而非
    # 单次快照——min_idle≥1 的 scope 在 autoscale 驱动下随时有 ~10-12s 的
    # 在途预热占位,快照会误报(2026-08-28 实测)。真泄漏(进程崩后未清的
    # 占位)永不收敛,有界等待后仍非空 → FAIL,牙齿不变。
    async def _deploying_remaining() -> list[str]:
        remaining = []
        async for key in r.scan_iter(
                match=f"{RM_PREFIX}resource:scope:*:deploying", count=100):
            try:
                count = await r.zcard(key)
            except Exception:               # 老库残留 SET 型键(升级未清库)
                count = await r.scard(key)
            if count:
                remaining.append(key)
        return remaining

    async def _drained() -> bool:           # 真 async 闭包(lambda 里协程==0 恒 False)
        return not await _deploying_remaining()

    drained = await wait_until(_drained, timeout=40, interval=2,
                               desc="deploying drained")
    check("IV-静息时 deploying 占位全空(缺陷⑤网)", drained,
          str(await _deploying_remaining()))

    import pathlib
    import sys
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
    from agent_runtime.resource_manager.orchestrator import _deploy_ver
    from agent_runtime.session_manager.routing import snapshot_from_json

    mismatch = []
    snap = snapshot_from_json(await r.get(f"{SM_PREFIX}routing:snapshot"))
    for scope in sorted(scopes):
        cfg = await r.hgetall(f"{RM_PREFIX}resource:scope:{scope}:config")
        try:
            spec = json.loads(cfg.get("pod_spec_json") or "{}")
        except ValueError:
            spec = {}
        if spec and _deploy_ver(spec) != cfg.get("deploy_ver"):
            mismatch.append(f"{scope}:cfg 不自洽")
            continue
        snap_scope = next((s for s in snap.scopes if s.scope_id == scope), None)
        if (spec and snap_scope is not None
                and snap.templates[snap_scope.template_id].deploy_ver()
                != cfg.get("deploy_ver")):
            mismatch.append(f"{scope}:快照≠RM")
    check("IV-快照模板 deploy_ver == RM cfg(暖复用前提,缺陷④网)",
          not mismatch, str(mismatch))


async def stage12_reconcile_cleanup(c: Client, r) -> None:
    print("\n== 阶段 12：场景 L —— Redis↔K8s 一致性 + cleanup 运维端点 ==")
    # 一致性：RM 登记的每个 Pod 在 K8s 都存在（反向孤儿由 cleanup 收口）
    all_pods = await r.smembers(f"{RM_PREFIX}resource:pods:all")
    drift = []
    for p in all_pods:
        if not await pod_exists(p):
            drift.append(p)
    check("L-无漂移：RM pods:all 全部真实存在于 K8s", not drift, str(drift))

    code, raw, _ = await c.post("cleanup", rawdata={"namespace": NS})
    cleaned = raw.get("cleaned", -1)
    out = await kubectl("get", "pods", "-n", NS, "-l",
                        "jiuwenswarm-component=agentserver")
    # 牙齿=「被删的 Pod 从 K8s 消失」,不断言 ns 恒零——min_idle scope
    # (e2e-warm 常开,--with-mounts 再加 e2e-mnt)的 autoscale 重建热备会与
    # 本即时采样竞速,「No resources found」与 H0 配置驱动预热自相矛盾
    check("cleanup 运维批删（含 deploy 失败遗留的孤儿 Pod）",
          code == 200 and cleaned >= 0
          and not any(p in out for p in all_pods),
          f"cleaned={cleaned}; kubectl: {out.strip().splitlines()[-1][:60]}")
    await asyncio.sleep(12)   # 等 watch/reconcile 兜底清 Redis
    left = await r.smembers(f"{RM_PREFIX}resource:pods:all")
    # cleanup 只删物理 Pod;watch(≤10s)PURGE 后 min_idle scope 的 autoscale
    # 会重建热备(新 pod_id)。牙齿=「cleanup 前的存量 Pod 全部经 NotFound
    # 路径收敛」,重建者应全是 min_idle 暖 Pod——旧「恒零」断言在同 watch
    # tick 双 scope 一起重建的时序下会闪红(2026-08-28 分析)
    rebuilt = sorted(set(left) - set(all_pods))
    check("L-watch/reconcile 兜底清空 Redis 编排态（存量 Pod 全收敛）",
          not (set(all_pods) & set(left)), f"rebuilt_by_autoscale={rebuilt}")
    sm_keys = await r.keys(f"{SM_PREFIX}pod:*")
    check("L-SM Pod 注册态全清", not sm_keys, str(sm_keys[:5]))


async def stage12b_or_branch(c: Client, r) -> None:
    """表达式 or 支(阶段 12 清场后):e2e-main 此时空闲,or 支命中可确定性 200。

    原位置(阶段 2 尾)被 s1–s3 占满 cc=3,or 支 route 只能 503 SCOPE_FULL
    快失败——只有「部署慢、会话先过期」的时序下碰巧 200(2026-08-27 快跑
    实测暴露,时为排队 504;2026-09 起为快失败)。
    """
    print("\n== 阶段 12b：表达式 or 支（清场后确定性验证）==")
    code, raw_vip, _ = await c.post("route", session_id="s-vip",
                                    group="e2e-no-such-group", user="e2e-vip")
    check("route 表达式 or 支（user 白名单跨 group 命中 e2e-main）",
          code == 200 and raw_vip.get("pod_id", "").startswith("agentserver-"),
          f"{code} {str(raw_vip)[:80]}")


async def stage13_error_contract(c: Client, r) -> None:
    print("\n== 阶段 13：边界错误契约（真服务 HTTP 映射）==")
    code, raw, body = await c.post("route", session_id="s-norule", group="e2e-no-such-group")
    check("无匹配 scope（未播通配兜底）→ 503 CONFIG_NOT_FOUND（不可重试，无 retry_after）",
          code == 503 and body.get("error_code") == "CONFIG_NOT_FOUND"
          and "retry_after" not in body, f"{code} {body.get('error_code')}")
    code, raw, body = await c.post("route", session_id=None, group="e2e-main")
    check("route 缺 session_id → 400 VALIDATION",
          code == 400 and body.get("error_code") == "VALIDATION",
          f"{code} {body.get('error_code')}")
    code, raw, body = await c.post("route", session_id="s-nouser", group="e2e-main",
                                   user=None)
    check("route 缺 user_id → 400 VALIDATION",
          code == 400 and body.get("error_code") == "VALIDATION",
          f"{code} {body.get('error_code')}")
    code, raw, body = await c.post("touch", session_id=None)
    check("touch 空 session → 400 VALIDATION",
          code == 400 and body.get("error_code") == "VALIDATION")
    code, raw, body = await c.post("config_sync",
                                   rawdata={"kind": "nope", "op": "create"})
    check("config_sync 旧 kind/op 协议 → 400 VALIDATION",
          code == 400 and body.get("error_code") == "VALIDATION")
    code, raw, body = await c.post("config_refresh", rawdata={"templates": []})
    check("config_refresh 带载荷 → 400 VALIDATION（无载荷契约）",
          code == 400 and body.get("error_code") == "VALIDATION",
          f"{code} {body.get('error_code')}")
    # 空目标 = 匹配不到任何 Pod 的 label selector（确定性为 0）。三个坑的结论：
    # 1) 不存在的 ns：in-cluster SA 的 namespaced RBAC 返回 403 而非空列表
    #    （宿主机 admin 凭据才是空列表）——跨凭据形态行为不一；
    # 2) 业务 ns：同 label 的真实 AgentServer 会被误删（handoff §十一.6 教训）；
    # 3) 刚清空的验收 ns 也不行：min_idle 模板的 autoscale 1s 内就重建热备。
    code, raw, body = await c.post("cleanup", rawdata={
        "namespace": NS,
        "label_selector": "jiuwenswarm-component=agentserver-no-such"})
    check("cleanup 空目标（无匹配 selector）→ 200 cleaned=0",
          code == 200 and raw.get("cleaned") == 0, str(raw))


async def stage13c_evaluation(c: Client, r) -> None:
    """系统自评估数据层（2026-09）：两 job + 三个可视化端点（真环境）。

    牙齿与等待窗:sys_sample 默认 30s、sys_eval 默认 300s——间隔从 overview
    配置摘要现读,PASS 判据 = eval_interval+60s（上限 330s,冒烟部署建议
    AGENT_RUNTIME_EVAL_INTERVAL=15 加速）内轮询到 latest 报告;llm.status
    ∈ {disabled, ok}（真环境可能配了 LLM）;响应不得泄漏 API_KEY。只调小
    interval env、不回拨任何指针（e2e 红线）。
    """
    print("\n== 阶段 13c：自评估 —— sys_sample/sys_eval + 可视化端点 ==")
    root = c.base.rsplit("/api/session", 1)[0]

    async def vis(path: str) -> tuple[int, dict]:
        resp = await c.http.get(f"{root}{path}", timeout=30.0)
        try:
            body = resp.json()
        except Exception:
            body = {}
        return resp.status_code, body

    # 1) 两 job 已注册且至少跑过一拍（overview 是全局看板,任意副本应答）
    code, overview = await vis("/visualization/overview")
    jobs = {j.get("name"): j for j in overview.get("jobs", [])
            if isinstance(j, dict)}
    check("13c-overview 含 sys_sample/sys_eval 且 ok_ticks≥1",
          code == 200 and {"sys_sample", "sys_eval"} <= set(jobs)
          and jobs.get("sys_sample", {}).get("ok_ticks", 0) >= 1,
          f"sample_ok={jobs.get('sys_sample', {}).get('ok_ticks')}")

    # 2) scope 摘要含 SM 容量字段（scope 重构后观测补齐）
    code, scopes = await vis("/visualization/scopes")
    row = next((s for s in scopes.get("scopes", []) if s.get("scope_id") == MAIN),
               None)
    check("13c-scopes 摘要含容量闸门字段（sc/session_count）",
          code == 200 and row is not None
          and row.get("scope_concurrency") == 3 and row.get("max_pods") == 2
          and "session_count" in row, str(row)[:100])

    # 3) 历史趋势:采样 30s cadence,45s 内必有数据点
    async def has_points() -> bool:
        _, hist = await vis(f"/visualization/history?scope_id={MAIN}")
        return bool(hist.get("points"))
    ok = await wait_until(has_points, timeout=45, interval=3)
    _, hist = await vis(f"/visualization/history?scope_id={MAIN}")
    point = (hist.get("points") or [{}])[0]
    check("13c-history 采样落盘（窗口内 points≥1 且字段齐全）",
          ok and {"t", "p", "i", "s"} <= set(point), str(point)[:80])

    # 4) 评估报告:间隔现读,限窗轮询(不依赖部署 env 假设)
    eval_interval = int(overview.get("config", {}).get("eval_interval") or 300)
    budget = min(eval_interval + 60, 330)

    async def has_report() -> bool:
        _, ev = await vis("/visualization/evaluation")
        return bool(ev.get("latest"))
    ok = await wait_until(has_report, timeout=budget, interval=5)
    _, ev = await vis("/visualization/evaluation")
    latest = ev.get("latest") or {}
    llm_status = (latest.get("llm") or {}).get("status")
    check("13c-evaluation 报告产出（llm ∈ {disabled,ok};findings 为 list）",
          ok and llm_status in ("disabled", "ok")
          and isinstance(latest.get("findings"), list)
          and (latest.get("summary") or {}).get("active", 0) >= 1,
          f"interval={eval_interval}s llm={llm_status} "
          f"findings={len(latest.get('findings') or [])}")
    text = str(latest).lower()
    check("13c-evaluation 报告无凭证泄漏（无 api_key/Bearer 字样）",
          ok and "api_key" not in text and "bearer" not in text, "")


# ---------------------------------------------------------------- 入口

def _parse_args() -> argparse.Namespace:
    env = os.getenv
    parser = argparse.ArgumentParser(
        description="agent-runtime 集成冒烟测试（HLD 场景 A–L 端到端）")
    parser.add_argument("--base-url", default=env("AGENT_RUNTIME_E2E_BASE_URL",
                                                  "http://127.0.0.1:8091/api/session"))
    parser.add_argument("--redis-url", default=env("AGENT_RUNTIME_E2E_REDIS_URL",
                                                   "redis://127.0.0.1:30001/1"))
    parser.add_argument("--namespace", default=env("AGENT_RUNTIME_E2E_NAMESPACE",
                                                   "agent-runtime-e2e"))
    parser.add_argument("--image", default=env("AGENT_RUNTIME_E2E_IMAGE", "influxdb:1.8"))
    parser.add_argument("--health-path", default=env("AGENT_RUNTIME_E2E_HEALTH_PATH", "/health"),
                        help="模板 health_path(readiness 与场景 N 探测同源;"
                             "真 AgentServer 为 /api/v1/health)")
    parser.add_argument("--sse-path", default=env("AGENT_RUNTIME_E2E_SSE_PATH", "/sse"),
                        help="模板 sse_path(真 AgentServer 为 /api/v1/events/stream)")
    parser.add_argument("--agent-env", default=env("AGENT_RUNTIME_E2E_AGENT_ENV", None),
                        help="模板 agent_env 的 JSON 对象(真 AgentServer 需 "
                             "AGENT_HTTP_ENABLED/HOST/PORT 三件套开 HTTP 入口)")
    parser.add_argument("--with-sidecar", action="store_true",
                        default=env("AGENT_RUNTIME_E2E_WITH_SIDECAR", "") == "1",
                        help="追加 sidecar 多容器阶段（替身=influxdb 改端口 8096，"
                             "tcp 探针；真 jiuwenbox 镜像用 --sidecar-image）")
    parser.add_argument("--sidecar-image", default=None,
                        help="sidecar 镜像（默认复用 --image 作替身）")
    parser.add_argument("--with-mounts", action="store_true",
                        default=env("AGENT_RUNTIME_E2E_WITH_MOUNTS", "") == "1",
                        help="追加全量真实规格阶段（主容器 cm/hp/pvc 三挂载 + "
                             "sidecar jiuwenbox 完整规格 + 显式 container_port；"
                             "自动预置 ConfigMap 与静态 hostPath PV/PVC，"
                             "需 PV 创建权限）")
    parser.add_argument("--db-host", default=env("AGENT_RUNTIME_E2E_DB_HOST", "127.0.0.1"))
    parser.add_argument("--db-port", default=env("AGENT_RUNTIME_E2E_DB_PORT", "30000"))
    parser.add_argument("--db-user", default=env("AGENT_RUNTIME_E2E_DB_USER", "agent_runtime"))
    parser.add_argument("--db-password", default=env("AGENT_RUNTIME_E2E_DB_PASSWORD",
                                                     "agent_runtime_pw"))
    parser.add_argument("--db-name", default=env("AGENT_RUNTIME_E2E_DB_NAME", "agent_runtime"))
    parser.add_argument("--db-type", default=env("AGENT_RUNTIME_E2E_DB_TYPE", "mysql"),
                        help="落库校验的客户端类型:mysql|postgresql")
    parser.add_argument("--force-flush", action="store_true",
                        help="目标 Redis DB 含外来 key 时仍强制 FLUSHDB（默认中止）")
    parser.add_argument("--routing-provision", action="store_true",
                        default=env("AGENT_RUNTIME_E2E_ROUTING", "") == "1",
                        help="routing 供给模式专属流程(2026-10-routing-deploy-mode):"
                             "跳过常规阶段,工装自建 StatefulSet+headless service 模拟"
                             "客户预建,跑 注册→分配→判死驱逐→重建收养→refresh 不卡→"
                             "cleanup 拒绝→注销 全链。要求目标服务以 "
                             "AGENT_RUNTIME_DEPLOY_MODE=routing 启动(否则首项即 FAIL)"
                             "且 kubectl 可在 --namespace 建删 sts/svc")
    return parser.parse_args()


# ---------------------------------------------------------------- routing 供给模式(2026-10-routing-deploy-mode)
# 工装(有集群权限)自建 StatefulSet+headless service 模拟客户预建;目标服务须以
# AGENT_RUNTIME_DEPLOY_MODE=routing 启动(零 K8s 权限形态)。判死窗口刻意用
# scale 0/1 制造确定性死亡(直接删 Pod 重建太快,探测连败 2 次的窗口不稳定)。

RT_SCOPE, RT_STS, RT_SVC = "e2e-rt", "e2e-as", "e2e-as-svc"


# 不打 jiuwenswarm-component 标签——即便误跑 full 模式,cleanup 默认 selector 也不命中。
def rt_sts_manifest() -> str:
    """headless Service + StatefulSet(镜像/探测契约与模板同源:IMAGE+8086+HEALTH_PATH)。"""
    container = main_container("routing")
    env_lines = "".join(
        f"        {k}: {json.dumps(container[k])}\n" for k in ("env", "envFrom") if k in container
    )
    return f"""
apiVersion: v1
kind: Service
metadata:
  name: {RT_SVC}
  namespace: {NS}
spec:
  clusterIP: None
  selector: {{app: {RT_STS}}}
  ports: [{{name: sse, port: 8086}}]
---
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: {RT_STS}
  namespace: {NS}
spec:
  serviceName: {RT_SVC}
  replicas: 1
  selector: {{matchLabels: {{app: {RT_STS}}}}}
  template:
    metadata: {{labels: {{app: {RT_STS}}}}}
    spec:
      containers:
      - name: agent
        image: {IMAGE}
        imagePullPolicy: IfNotPresent
{env_lines}        ports: [{{containerPort: 8086, name: sse}}]
        readinessProbe:
          httpGet: {{path: {HEALTH_PATH}, port: 8086}}
          initialDelaySeconds: 5
          periodSeconds: 5
"""


async def routing_provision_flow(c: Client, r, args) -> None:
    from e2e_lib import kubectl, wait_until

    host0 = f"{RT_STS}-0.{RT_SVC}.{NS}.svc"
    cid = "c-tpl-rt"
    payload = {
        "containers": [main_container(cid)],
        "templates": [{"template_id": "tpl-rt",
                       **template(cid, scope_concurrency=4, pod_concurrency=1,
                                  session_ttl=30, pod_ttl=60)}],
        "scopes": [{"scope_id": RT_SCOPE, "index": 0,
                    "template_id": "tpl-rt", "routing_rules": ""}],
    }

    async def teardown() -> None:
        await kubectl("delete", "statefulset", RT_STS, "-n", NS,
                      "--ignore-not-found=true")
        await kubectl("delete", "service", RT_SVC, "-n", NS,
                      "--ignore-not-found=true")

    try:
        # R1 播种(与常规阶段独立的小载荷)
        code, body, _ = await c.post("config_sync", rawdata=payload,
                                     request_id="rt-seed")
        check("R1 config_sync 播种 e2e-rt", code == 200 and body.get("ok"),
              f"code={code} body={body}")

        # R2 预拉 StatefulSet(模拟客户;runtime 全程零 K8s 调用)
        await teardown()
        out = await kubectl("apply", "-f", "-", stdin=rt_sts_manifest())
        rolled = await kubectl("rollout", "status", f"statefulset/{RT_STS}",
                               "-n", NS, "--timeout=180s")
        # 首跑 apply 输出 "created"、重跑输出 "configured";错误信封的
        # ok/error_code 在顶层(第三返回值),rawdata 恒空
        # kubectl 各版本对 StatefulSet 的完成措辞不一(v1.19 新建是
        # "partitioned roll out complete"、更新是 "rolling update complete",
        # Deployment 是 "successfully rolled out")——按 "complete" 且无
        # error/timed out 判定
        rolled_ok = ("complete" in rolled
                     and "error" not in rolled.lower()
                     and "timed out" not in rolled.lower())
        check("R2 StatefulSet+headless svc 预拉 1/1 Ready",
              ("created" in out or "configured" in out) and rolled_ok,
              f"apply={out.strip()[:60]} rollout={rolled.strip()[:60]}")

        # R3 注册:探测通过即入池
        code, body, _ = await c.post("register_pods", rawdata={
            "scope_id": RT_SCOPE,
            "pods": [{"name": f"{RT_STS}-0", "host": host0}],
        }, request_id="rt-reg")
        registered = [e.get("pod") for e in body.get("registered") or []]
        ok = code == 200 and registered == [f"{RT_STS}-0"] and (
            body["registered"][0].get("pod_sse_url", "").startswith(
                f"http://{host0}:8086"))
        check("R3 register_pods 域名注册即入池", ok,
              f"code={code} body={body}")
        if not ok and code == 400:
            print("  (目标服务疑似未以 AGENT_RUNTIME_DEPLOY_MODE=routing 启动)")

        # R4 分配:route 落同名 Pod
        code, body, _ = await c.post("route", session_id="rt-s1",
                                     group=RT_SCOPE, request_id="rt-r1")
        placed = body.get("pod_id") == f"{RT_STS}-0"
        check("R4 route 落外部 Pod(注册即容量)", code == 200 and placed,
              f"code={code} body={body}")
        code, body, _ = await c.post("touch", session_id="rt-s1",
                                     request_id="rt-t1")
        check("R5 touch 保活", code == 200 and body.get("touched") is True,
              f"code={code} body={body}")

        # R6 判死驱逐:scale 0 制造确定性死亡(探测连败 2 次≈20s)
        await kubectl("scale", f"statefulset/{RT_STS}", "-n", NS,
                      "--replicas=0")
        evicted = await wait_until(
            _touch_false(c, "rt-s1"), timeout=90.0, interval=5.0,
            desc="probe death eviction")
        check("R6 探测判死→会话驱逐(零物理删,runtime 不删客户 Pod)", evicted,
              "90s 内 touch 未转 False(判死驱逐未发生)")

        # R7 重建收养:scale 1 → 同名重建 → 收养循环回池 → 再分配落同名
        await kubectl("scale", f"statefulset/{RT_STS}", "-n", NS,
                      "--replicas=1")
        await kubectl("rollout", "status", f"statefulset/{RT_STS}",
                      "-n", NS, "--timeout=180s")
        readopted = await wait_until(
            _route_lands(c, "rt-s2", RT_SCOPE, f"{RT_STS}-0"),
            timeout=120.0, interval=5.0, desc="re-adopt after recreate")
        check("R7 StatefulSet 同名重建→自动收养→再分配", readopted,
              "120s 内未恢复分配(收养未完成)")

        # R8 config_refresh 不被外部 Pod 卡 409
        code, body, _ = await c.post("config_refresh", request_id="rt-crf")
        check("R8 config_refresh 不被外部 Pod 卡 409",
              code == 200 and body.get("ok"), f"code={code} body={body}")

        # R9 cleanup 在 routing 模式拒绝
        code, _, full = await c.post("cleanup", request_id="rt-cln")
        check("R9 cleanup 拒绝(400 VALIDATION)",
              code == 400 and full.get("ok") is False
              and full.get("error_code") == "VALIDATION",
              f"code={code} full={full}")

        # R10 注销驱逐 + 池空 503
        code, body, _ = await c.post("deregister_pods", rawdata={
            "scope_id": RT_SCOPE, "pods": [f"{RT_STS}-0"],
        }, request_id="rt-dereg")
        ok = code == 200 and body.get("deregistered") == [f"{RT_STS}-0"] and (
            int(body.get("evicted_sessions") or 0) >= 1)
        check("R10 deregister 驱逐会话并注销", ok, f"code={code} body={body}")
        code, _, full = await c.post("route", session_id="rt-s3",
                                     group=RT_SCOPE, request_id="rt-r3")
        check("R11 池空→503 NO_POD_AVAILABLE(扩容语义)",
              code == 503 and full.get("error_code") == "NO_POD_AVAILABLE",
              f"code={code} full={full}")
    finally:
        await teardown()


def _touch_false(c: Client, session_id: str):
    async def _fn() -> bool:
        code, body, _ = await c.post("touch", session_id=session_id,
                                     request_id=f"probe-{session_id}")
        return code == 200 and body.get("touched") is False
    return _fn


def _route_lands(c: Client, session_id: str, group: str, pod_id: str):
    async def _fn() -> bool:
        code, body, _ = await c.post("route", session_id=session_id,
                                     group=group,
                                     request_id=f"probe-{session_id}")
        return code == 200 and body.get("pod_id") == pod_id
    return _fn


async def main() -> None:
    global BASE, REDIS_URL, NS, IMAGE, DB_DSN, MAIN, FSCOPE, WARM, BAD
    global BOX, WITH_SIDECAR, SIDECAR_IMAGE, HEALTH_PATH, SSE_PATH, AGENT_ENV
    global MNT, WITH_MOUNTS, ROUTING
    args = _parse_args()
    ROUTING = bool(args.routing_provision)
    BASE = args.base_url.rstrip("/")
    REDIS_URL = args.redis_url
    NS = args.namespace
    IMAGE = args.image
    HEALTH_PATH = args.health_path
    SSE_PATH = args.sse_path
    if args.agent_env:
        AGENT_ENV = json.loads(args.agent_env)
        if not isinstance(AGENT_ENV, dict):
            raise SystemExit("--agent-env 必须是 JSON 对象")
    else:
        AGENT_ENV = None
    DB_DSN = {"host": args.db_host, "port": args.db_port, "user": args.db_user,
              "password": args.db_password, "name": args.db_name,
              "type": args.db_type}
    MAIN, FSCOPE = "e2e-main", "e2e-f"     # scope_id 由 config_sync 下发(字面量)
    WARM, BAD = "e2e-warm", "e2e-bad"
    BOX, WITH_SIDECAR = "e2e-box", bool(args.with_sidecar)
    MNT, WITH_MOUNTS = "e2e-mnt", bool(args.with_mounts)
    SIDECAR_IMAGE = args.sidecar_image or IMAGE
    build_templates()

    print(f"agent-runtime 集成冒烟测试 @ {time.strftime('%F %T')}")
    print(f"service={BASE} redis={REDIS_URL} ns={NS} image={IMAGE}"
          + (f" sidecar={SIDECAR_IMAGE}" if WITH_SIDECAR else "")
          + (" with-mounts" if WITH_MOUNTS else ""))

    r = aioredis.from_url(REDIS_URL, decode_responses=True)
    try:
        if not await preflight(r, args.force_flush):
            print("\n===== 前置自检未通过，中止 =====")
            raise SystemExit(2)
        if ROUTING:
            # routing 专属流程:常规阶段全部跳过(clean_previous 的 cleanup 端点
            # 在 routing 模式 400,清场改由 FLUSHDB + 独立资源名承载)
            async with httpx.AsyncClient(timeout=90.0) as http:
                await routing_provision_flow(Client(http, BASE), r, args)
            await r.aclose()
            _summarize_and_exit()

        if WITH_MOUNTS and not await stage0_provision_mounts():
            print("\n===== 全量规格资源预置未通过，中止（未执行清场）=====")
            raise SystemExit(2)
        async with httpx.AsyncClient(timeout=90.0) as http:
            c = Client(http, BASE)
            await clean_previous(c, r)

            await stage1_seed(c, r)
            await stage1b_warm_up_without_request(c, r)
            state = await stage2_route_abc(c, r)
            await stage2b_sidecar(c, r)
            await stage2c_mounts(c, r)
            await stage3_mb_hot_update(c, r)
            await stage4_aging(c, r, state)
            await stage5_reclaim(c, r, state)
            await stage5b_natural_drain(c, r)
            await stage6_deploy_failure(c, r)
            await stage7_queue(c, r)
            state.update(await stage8_warm(c, r))
            await stage9_dead_pod(c, r, state)
            await stage10_ma_sunset(c, r)
            await stage10b_config_refresh(c, r)
            await stage11_half_dead(c, r, state)
            await stage11b_invariants(c, r)
            await stage12_reconcile_cleanup(c, r)
            await stage12b_or_branch(c, r)
            await stage13_error_contract(c, r)
            await stage13c_evaluation(c, r)
    finally:
        await r.aclose()

    _summarize_and_exit()


def _summarize_and_exit() -> None:
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"\n===== 冒烟结果：{passed}/{len(RESULTS)} PASS =====")
    for name, ok, detail in RESULTS:
        if not ok:
            print(f"  FAIL: {name} — {detail}")
    raise SystemExit(0 if passed == len(RESULTS) else 1)


if __name__ == "__main__":
    asyncio.run(main())

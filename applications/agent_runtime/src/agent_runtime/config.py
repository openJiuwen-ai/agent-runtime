# coding: utf-8
"""agent-runtime 应用配置（环境变量，server/local 双模式）。

框架级配置（host/port/redis/db）走 ServiceConfig.from_env()
（``OPENJIUWEN_SERVICE_*`` 环境变量，见 service/config.py）；本文件只放
本服务自有配置（``AGENT_RUNTIME_*``）。
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass

# SM/RM 键域带 Redis Cluster hash tag（{xxx}）：cluster 下模块键域同槽，多键 Lua
# 保持原子；单实例/哨兵下 {} 无语义。
SERVICE_PREFIX = "/api/session"      # 唯一 App 的 prefix（端口 8091）


def user_key_prefix() -> str:
    """用户级键命名空间前缀；env 未设置返回空串。

    env 名与框架 ``ServiceConfig.from_env`` 读取的同名变量一致（其缺省
    ``service``，见 service/config.py）。
    空串语义 = SM/RM/JOB 键名与历史版本逐字节一致（存量部署升级零迁移）。
    启动/构造时调用（不做 import 期 env 读取）。
    """
    return os.getenv("OPENJIUWEN_SERVICE_REDIS_KEY_PREFIX", "").strip()


def sm_key_prefix() -> str:
    """SM 键域完整前缀：用户前缀 + hash tag 域 ``{session_manager}``（cluster 下同槽）。"""
    return f"{user_key_prefix()}{{session_manager}}"


def rm_key_prefix() -> str:
    """RM 键域完整前缀：用户前缀 + hash tag 域 ``{resource_manager}``（cluster 下同槽）。"""
    return f"{user_key_prefix()}{{resource_manager}}"



def job_lock_key(name: str) -> str:
    """周期任务选主/执行锁键：``[前缀:]{agent_runtime:job:<name>}``。

    与 SM/RM/eval 同模式：用户前缀在 hash tag 外，tag=``agent_runtime:job:<name>``
    （candidates/winner 双键 Lua 同槽）。winner/candidates 派生键由 coordinator
    以 lock_key 直接后拼（tag 幂等），各 job 独占自己的 cluster 槽位。
    """
    return f"{user_key_prefix()}{{agent_runtime:job:{name}}}"


logger = logging.getLogger("agent_runtime.config")

_SA_NS_FILE = "/var/run/secrets/kubernetes.io/serviceaccount/namespace"

# Lite/OCP 专用安全配置：只从 Runtime Deployment 的环境变量传入，默认全空=关闭。
AGENT_RUNTIME_LITE_SELINUX_TYPE = "AGENT_RUNTIME_LITE_SELINUX_TYPE"
AGENT_RUNTIME_LITE_SECCOMP_LOCALHOST = "AGENT_RUNTIME_LITE_SECCOMP_LOCALHOST"
AGENT_RUNTIME_LITE_APPROVED_IMAGE = "AGENT_RUNTIME_LITE_APPROVED_IMAGE"


@dataclass(frozen=True)
class LiteSecurityApproval:
    """管理员在 Runtime Deployment 上批准的 Lite sidecar 安全配置。"""

    selinux_type: str
    approved_image: str
    seccomp_localhost_profile: str | None = None


def _env_lite_security() -> LiteSecurityApproval | None:
    """读取并校验 Lite 安全批准配置；空配置返回 None，部分/非法配置启动即 raise。"""
    from openjiuwen_runtime.foundation.config_contract.containers import (
        validate_lite_seccomp_localhost_profile,
        validate_lite_selinux_type,
    )
    from openjiuwen_runtime.foundation.config_contract.errors import (
        is_contract_error,
    )

    selinux_type = (os.getenv(AGENT_RUNTIME_LITE_SELINUX_TYPE) or "").strip()
    localhost = (os.getenv(AGENT_RUNTIME_LITE_SECCOMP_LOCALHOST) or "").strip()
    image = (os.getenv(AGENT_RUNTIME_LITE_APPROVED_IMAGE) or "").strip()
    if not (selinux_type or localhost or image):
        return None
    if not selinux_type:
        raise ValueError(
            f"{AGENT_RUNTIME_LITE_SELINUX_TYPE} is required when Lite security "
            "settings are configured")
    if not image:
        raise ValueError(
            f"{AGENT_RUNTIME_LITE_APPROVED_IMAGE} is required when "
            f"{AGENT_RUNTIME_LITE_SELINUX_TYPE} is configured")
    if len(image) > 512 or any(ch.isspace() for ch in image):
        raise ValueError(
            f"invalid {AGENT_RUNTIME_LITE_APPROVED_IMAGE}={image!r}: "
            "must be a non-empty image reference without whitespace")
    try:
        validate_lite_selinux_type(
            selinux_type, AGENT_RUNTIME_LITE_SELINUX_TYPE)
        if localhost:
            validate_lite_seccomp_localhost_profile(
                localhost, AGENT_RUNTIME_LITE_SECCOMP_LOCALHOST)
    except Exception as exc:
        if not is_contract_error(exc):
            raise
        raise ValueError(
            f"invalid Lite security configuration: {exc}") from exc
    return LiteSecurityApproval(
        selinux_type=selinux_type,
        approved_image=image,
        seccomp_localhost_profile=localhost or None,
    )


def own_namespace() -> str:
    """default_namespace 解析链:POD_NAMESPACE env(显式覆盖/downward API)
    > in-cluster SA namespace 文件(Pod 必挂,自身 ns,零部署配置)> "default"。

    2026-09-17 cyz2 实录:镜像带"删 AGENT_RUNTIME_DEFAULT_NAMESPACE"新代码 +
    旧部署模板无 POD_NAMESPACE 注入 → 空 ns 模板落字面 "default" → SA 越
    ns 建 Pod 403;SA 文件兜底使存量部署零改动自愈(env 仍可显式覆盖)。
    """
    ns = (os.getenv("POD_NAMESPACE") or "").strip()
    if ns:
        return ns
    try:
        with open(_SA_NS_FILE, encoding="utf-8") as f:
            ns = f.read().strip()
    except OSError:
        return "default"
    return ns or "default"


def _env_float(name: str, default: float) -> float:
    """float 型 env(现用户:健康探测超时 / 评估 LLM 超时)。"""
    try:
        return float(os.getenv(name, "") or default)
    except ValueError:
        logger.warning("invalid float env, using default: name=%s raw=%r default=%s",
                       name, os.getenv(name), default)
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "") or default)
    except ValueError:
        # env 手误（如 "1O"）静默回退默认值会掩盖部署配错——必须留痕
        logger.warning("invalid int env, using default: name=%s raw=%r default=%s",
                       name, os.getenv(name), default)
        return default


def _env_bool(name: str, default: bool = False) -> bool:
    raw = (os.getenv(name) or "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def _env_redis_lua(name: str) -> bool:
    """AGENT_RUNTIME_REDIS_LUA 专用解析：仅显式 on/off，非法值启动 raise。

    不沿用 _env_bool 的静默回退——模式配错静默回 on 会让禁 EVAL 环境以
    Lua 模式启动、首个 Redis 操作才炸，掩盖部署问题。
    """
    raw = (os.getenv(name) or "").strip().lower()
    if not raw:
        return True
    if raw in ("on", "1", "true", "yes"):
        return True
    if raw in ("off", "0", "false", "no"):
        return False
    raise ValueError(
        f"invalid {name}={os.getenv(name)!r}: 仅接受 on|off（默认 on）"
    )


def _env_scope_reindex(name: str) -> str:
    """AGENT_RUNTIME_RM_SCOPE_REINDEX 解析：auto|off|force，非法值启动 raise。

    同 _env_redis_lua 的理由：配错静默回 auto 会在百万键公用库上多付一次
    数分钟的全库 SCAN（后台跑不阻断服务，但白烧 Redis），应在启动就暴露。
    """
    raw = (os.getenv(name) or "").strip().lower()
    if not raw:
        return "auto"
    if raw in ("auto", "off", "force"):
        return raw
    raise ValueError(
        f"invalid {name}={os.getenv(name)!r}: 仅接受 auto|off|force（默认 auto）"
    )


def _env_deploy_mode(name: str) -> str:
    """AGENT_RUNTIME_DEPLOY_MODE 专用解析：仅显式 full|routing|subprocess|adx，非法值启动 raise。

    full=自建/自删 agent-server Pod（缺省，行为不变）；routing=客户 StatefulSet
    预建 + 注册，本服务只分配不建删、零 K8s API 调用（2026-10 routing 供给模式）；
    subprocess=本机进程级拉起 AgentServer（轻量单机形态，无 K8s 依赖，2026-11
    jiuwenswarm-ee-lite）：pod_spec 容器规范形翻译为子进程命令/env，端口动态分配。
    同 _env_redis_lua 的 fail-fast 理由：模式配错静默回 full 会让受限权限环境
    以托管模式启动、首个 deploy/delete 才撞 403，掩盖部署配错。
    """
    raw = (os.getenv(name) or "").strip().lower()
    if not raw:
        return "full"
    if raw in ("full", "routing", "subprocess", "adx"):
        return raw
    raise ValueError(
        f"invalid {name}={os.getenv(name)!r}: 仅接受 full|routing|subprocess|adx（默认 full）"
    )


@dataclass(frozen=True)
class AgentRuntimeConfig:
    """本服务自有配置。"""

    mode: str = "server"                       # server | local（local=fake 依赖）
    kubeconfig: str | None = None              # 空 = 集群内 ServiceAccount
    default_namespace: str = "default"
    # agent-server Pod 供给模式（AGENT_RUNTIME_DEPLOY_MODE=full|routing|subprocess|adx，
    # 默认 full）：full=自建/自删；routing=客户 StatefulSet 预建 + register_pods
    # 注册，只分配不建删（零 K8s API 调用，SA 无需任何 pods 权限）；
    # subprocess=本机进程级拉起（轻量单机，无 K8s 依赖）
    deploy_mode: str = "full"
    # 周期任务（秒）；SM 设计 §7 / RM 设计 §5.4 默认表
    sweep_interval: int = 1                    # SM：到期 pass + 空 Pod pass
    autoscale_interval: int = 1                # RM：min_idle 热备补位
    reclaim_interval: int = 1                  # RM：idle 超 pod_ttl 回收
    watch_interval: int = 10                   # RM：死 Pod 轮询 + 健康探测
    reconcile_interval: int = 30               # RM：孤儿对账
    health_probe_timeout: float = 3.0          # RM：健康探测单次 HTTP 超时
                                               # （默认与 k8s.HEALTH_PROBE_TIMEOUT 同源；
                                               # AgentServer 慢启动/高负载误杀时调大）
    # route 行为
    default_session_ttl: int = 60
    # Redis 无 Lua 兼容模式（AGENT_RUNTIME_REDIS_LUA=on|off，默认 on）：
    # off = SM/RM 状态层走 WATCH/MULTI/EXEC 实现，框架层锁/选主同步降级
    redis_lua: bool = True
    # RM scope 索引回填（AGENT_RUNTIME_RM_SCOPE_REINDEX=auto|off|force，默认
    # auto）：auto = 无完成标记才做一次全库 SCAN 回填（存量库迁移）；off = 永不
    # 回填（索引只靠 config_sync 下发自建）；force = 无条件重扫（修索引漂移）。
    # 常态枚举恒读索引集合，与本项无关，见 resource_manager/state.known_scope_ids
    rm_scope_reindex: str = "auto"
    # 系统自评估（.agents/agent-docs/specs/agent_runtime/evaluation.md）：采样/评估两 job + LLM 分析（默认禁用）
    eval_sample_interval: int = 30             # sys_sample：趋势采样间隔（下限钳 5s）
    eval_interval: int = 300                   # sys_eval：评估报告间隔（下限钳 30s）
    eval_llm_base_url: str = ""                # OpenAI 兼容端点；与 model 均非空才启用
    eval_llm_api_key: str = ""                 # 可空（内网免鉴权端点）；绝不进日志/报告
    eval_llm_provider: str = "openai"          # 协议(openai 兼容;新协议适配见
                                               # evaluation/llm.py 模块注释的配方)
    eval_llm_model: str = ""
    eval_llm_timeout: float = 60.0             # 须 < TICK_TIMEOUTS.sys_eval
    eval_llm_disable_thinking: bool = False    # 推理模型(GLM 等)关思考：reasoning
                                               # 计入 max_tokens 预算会吃空
                                               # content；vLLM chat_template_kwargs
                                               # 开关，非 vLLM 端点勿开
    eval_llm_max_tokens: int = 16384           # 预算是上限非计费(按实际生成计),
                                               # 推理模型 reasoning 计入预算,默认
                                               # 抬到盖住 reasoning+答案(实测
                                               # GLM-5.3 需 ~16k);常规模型输出仅
                                               # 数百 token,抬高零日常成本
    eval_pod_budget: int = 0                   # 集群 AgentServer Pod 预算；0=预算规则关闭
    # Lite/OCP 专用安全批准（默认 None=关闭，行为与历史完全一致）
    lite_security: LiteSecurityApproval | None = None

    @classmethod
    def from_env(cls) -> "AgentRuntimeConfig":
        return cls(
            mode=os.getenv("AGENT_RUNTIME_MODE", "server").strip().lower(),
            kubeconfig=os.getenv("AGENT_RUNTIME_KUBECONFIG") or None,
            deploy_mode=_env_deploy_mode("AGENT_RUNTIME_DEPLOY_MODE"),
            # 解析链见 own_namespace():POD_NAMESPACE env > SA 文件 > "default"
            default_namespace=own_namespace(),
            sweep_interval=_env_int("AGENT_RUNTIME_SWEEP_INTERVAL", 1),
            autoscale_interval=_env_int("AGENT_RUNTIME_AUTOSCALE_INTERVAL", 1),
            reclaim_interval=_env_int("AGENT_RUNTIME_RECLAIM_INTERVAL", 1),
            watch_interval=_env_int("AGENT_RUNTIME_WATCH_INTERVAL", 10),
            reconcile_interval=_env_int("AGENT_RUNTIME_RECONCILE_INTERVAL", 30),
            health_probe_timeout=_env_float(
                "AGENT_RUNTIME_HEALTH_PROBE_TIMEOUT", 3.0),
            default_session_ttl=_env_int("AGENT_RUNTIME_DEFAULT_SESSION_TTL", 60),
            redis_lua=_env_redis_lua("AGENT_RUNTIME_REDIS_LUA"),
            rm_scope_reindex=_env_scope_reindex(
                "AGENT_RUNTIME_RM_SCOPE_REINDEX"),
            eval_sample_interval=_env_int("AGENT_RUNTIME_EVAL_SAMPLE_INTERVAL", 30),
            eval_interval=_env_int("AGENT_RUNTIME_EVAL_INTERVAL", 300),
            eval_llm_base_url=(os.getenv("AGENT_RUNTIME_EVAL_LLM_BASE_URL") or "").strip(),
            eval_llm_api_key=os.getenv("AGENT_RUNTIME_EVAL_LLM_API_KEY") or "",
            eval_llm_provider=(os.getenv("AGENT_RUNTIME_EVAL_LLM_PROVIDER")
                               or "openai").strip().lower(),
            eval_llm_model=(os.getenv("AGENT_RUNTIME_EVAL_LLM_MODEL") or "").strip(),
            eval_llm_timeout=_env_float("AGENT_RUNTIME_EVAL_LLM_TIMEOUT", 60.0),
            eval_llm_disable_thinking=_env_bool(
                "AGENT_RUNTIME_EVAL_LLM_DISABLE_THINKING"),
            eval_llm_max_tokens=_env_int(
                "AGENT_RUNTIME_EVAL_LLM_MAX_TOKENS", 16384),
            eval_pod_budget=_env_int("AGENT_RUNTIME_EVAL_POD_BUDGET", 0),
            lite_security=_env_lite_security(),
        )

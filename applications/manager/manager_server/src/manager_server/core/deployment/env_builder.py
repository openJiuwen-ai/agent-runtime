"""部署参数 → deploy.sh 的 .env.custom 生成与派生。

白名单 + 校验规则与 deploy/jiuwenswarm-ee 的 var_handler.sh 对齐（命名空间 DNS label、
镜像字符集、副本正整数、部署模式枚举）；CLUSTER_TYPE/MODE 由服务端强制写死，
不接受请求传入。值不得包含引号/反斜杠/换行（bash env 读取器与 YAML 渲染的安全边界）。
"""

from __future__ import annotations

import os
import re
from pathlib import Path

# K8s DNS label：小写字母/数字/连字符，不以连字符首尾，最长 63（与前端一致）
K8S_NS_RE = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")
# 与 var_handler.sh check_image_vars 同源
ENV_VALUE_RE = re.compile(r"^[A-Za-z0-9._:@/+,-]+$")
# 值内禁止出现的环境（引号/反斜杠/换行会破坏 env 读取器或 YAML 渲染）
UNSAFE_VALUE_CHARS_RE = re.compile(r'["\\\r\n]')

VALID_DEPLOY_MODES = ("routing", "full")
VALID_DB_TYPES = ("mariadb", "mysql", "postgresql")

# 镜像变量（global_vars.sh IMAGE_VARS + 模式/沙箱分支校验的两个）
IMAGE_ENV_KEYS = (
    "AGENTSERVER_IMAGE",
    "GATEWAY_IMAGE",
    "WEB_IMAGE",
    "WEB_SERVER_IMAGE",
    "IDENTITY_IMAGE",
    "MANAGER_SERVER_IMAGE",
    "MANAGER_WEB_IMAGE",
    "MARIADB_IMAGE",
    "MYSQL_IMAGE",
    "POSTGRESQL_IMAGE",
    "REDIS_IMAGE",
    "MINIO_IMAGE",
    "AGENT_RUNTIME_IMAGE",
    "JIUWENBOX_IMAGE",
)

REPLICA_ENV_KEYS = (
    "AGENT_SERVER_REPLICAS",
    "GATEWAY_REPLICAS",
    "WEB_REPLICAS",
    "WEB_SERVER_REPLICAS",
    "IDENTITY_REPLICAS",
    "MANAGER_SERVER_REPLICAS",
    "MANAGER_WEB_REPLICAS",
    "AGENT_RUNTIME_REPLICAS",
    "AGENT_MEMORY_REPLICAS",
)

# 请求/默认表允许出现的全部 env 键（拼 .env.custom 时白名单过滤）
ALLOWED_ENV_KEYS = frozenset(
    {
        *IMAGE_ENV_KEYS,
        *REPLICA_ENV_KEYS,
        "AGENT_MEMORY_IMAGE",
        "AGENT_MEMORY_STORAGE_SIZE",
        "AGENT_MEMORY_WORKLOAD",
        "AGENT_MEMORY_VECTOR_INDEX",
        # 形态
        "AGENT_RUNTIME_DEPLOY_MODE",
        "SANDBOX_TYPE",
        "JIUWENBOX_PORT",
        # 数据库（外置/内置凭证与选型）
        "DB_TYPE",
        "DB_HOST",
        "DB_PORT",
        "DB_USER",
        "DB_PASSWORD",
        "WEB_SERVER_DB_USER",
        "WEB_SERVER_DB_PASSWORD",
        "MARIADB_ROOT_PASSWORD",
        "MYSQL_ROOT_PASSWORD",
        "POSTGRES_PASSWORD",
        "GATEWAY_DB_NAME",
        "WEB_DB_NAME",
        "MANAGER_DB_NAME",
        "GATEWAY_PG_SCHEMA",
        "WEB_PG_SCHEMA",
        "MANAGER_PG_SCHEMA",
        # Redis（外置）
        "REDIS_HOST",
        "REDIS_PORT",
        "REDIS_USER",
        "REDIS_PASSWORD",
        "REDIS_MODE",
        # 对象存储（外置 OBS/S3）
        "OBS_URL",
        "OBS_BUCKET",
        "OBS_ACCESS_KEY",
        "OBS_SECRET_KEY",
        "OBS_SECURE",
        "OBS_REGION",
        # 存储
        "DATA_STORAGE_CLASS",
        "WORKSPACE_STORAGE_CLASS",
        # NodePort
        "MANAGER_WEB_NODE_PORT",
        "WEB_NODE_PORT",
        "WEB_TLS_VERIFY",
        "WEB_TLS_HOSTS",
        "GATEWAY_IDENTITY_CENTER_URL",
        "GATEWAY_IDENTITY_CENTER_ALLOW_INSECURE_HTTP",
        "TEAM_SKILLS_HUB_BASE_URL",
        "TEAM_SKILLS_HUB_AUTH_MODE",
        "TEAM_SKILLS_HUB_PUBLISH_CREDENTIAL_REF",
        # openshift 形态集群接入（API 地址 / 自签开关；经快照-defaults-任务链路流动）
        "CLUSTER_API_SERVER",
        "CLUSTER_API_INSECURE",
    }
)

# 密码/密钥类键（API 响应须掩码）
SENSITIVE_KEY_MARKERS = ("PASSWORD", "SECRET", "ACCESS_KEY")

# 管理面组件键（镜像 + 副本）：部署功能只部署产品面（manager 组不经其部署），
# 这些键对使用方无意义，defaults 响应不展示；但任务生成 .env.custom 时仍需取值
# （deploy.sh 的 check_image_vars 无条件校验全量 IMAGE_VARS），故仅展示层过滤、
# 存储保持完整
MANAGER_PLANE_ENV_KEYS = (
    "IDENTITY_IMAGE",
    "MANAGER_SERVER_IMAGE",
    "MANAGER_WEB_IMAGE",
    "IDENTITY_REPLICAS",
    "MANAGER_SERVER_REPLICAS",
    "MANAGER_WEB_REPLICAS",
)

# 强制键名：不接受请求/默认表传入（值由服务端写死；CLUSTER_TYPE 取值随集群形态）
FORCED_KEY_NAMES = frozenset({"CLUSTER_TYPE", "MODE", "MANAGER_PLANE_NS"})
# 兼容旧引用（测试等）：k8s 形态下的强制键值
FORCED_ENV = {"CLUSTER_TYPE": "k8s", "MODE": "product"}

# pod 内 namespace 投射文件（manager-server 部署子进程注入 MANAGER_PLANE_NS 用）
_SA_NAMESPACE_FILE = "/var/run/secrets/kubernetes.io/serviceaccount/namespace"


def _detect_manager_plane_ns() -> str:
    """manager-server 自身所在 ns：显式 env 覆盖 > SA namespace 文件；源码运行返回空。

    部署子进程据此渲染 web / web-server 的 identity / manager-server 跨 ns
    上游地址（deploy.sh resolve_manager_plane_urls）；空值不注入（CLI 单 ns 语义）。
    """
    explicit = os.environ.get("MANAGER_PLANE_NS", "").strip()
    if explicit:
        return explicit
    try:
        if Path(_SA_NAMESPACE_FILE).is_file():
            ns = Path(_SA_NAMESPACE_FILE).read_text(encoding="utf-8").strip()
            if ns:
                return ns
    except OSError:
        pass
    return ""


def _manager_plane_db_env() -> dict:
    """管理面自身 DB 事实（本进程 env；manager up 渲染注入）。

    企业版用户面的 web-server 经只读账号读**管理面库**的 user_access_* 视图
   （shared_views.initialize_user_access 在 manager 库建视图并授权该账号）。
    跨 ns 部署产品面时按管理面真实库名/账号渲染，替代按产品面 ns 派生的
    manager_<产品面ns>（无人建库建账，web-server 永不 ready）。
    约束：两平面共用同一 DB 实例（内置共享或同外置实例；内置形态天然成立）。
    三键不全（如源码运行无这些 env）则整体不注入，回落 CLI 单 ns 派生语义。
    """
    name = os.environ.get("MANAGER_DB_NAME", "").strip()
    user = os.environ.get("WEB_SERVER_DB_USER", "").strip()
    password = os.environ.get("WEB_SERVER_DB_PASSWORD", "").strip()
    if not (name and user and password):
        return {}
    facts = {
        "MANAGER_DB_NAME": name,
        "WEB_SERVER_DB_USER": user,
        "WEB_SERVER_DB_PASSWORD": password,
    }
    schema = os.environ.get("MANAGER_PG_SCHEMA", "").strip()
    if schema:
        facts["MANAGER_PG_SCHEMA"] = schema
    return facts


def manager_plane_defaults(existing: dict | None = None) -> dict:
    """产品面部署默认参数的管理面侧补全：仅集群内运行（可探测 plane ns）且键缺失时
    填补 DB 事实；显式 defaults / 请求覆盖仍优先（操作员可另行配置只读账号）。
    调用方以 ``{**manager_plane_defaults(stored), **stored}`` 合成有效 defaults。"""
    if not _detect_manager_plane_ns():
        return {}
    return {
        key: value
        for key, value in _manager_plane_db_env().items()
        if not (existing or {}).get(key)
    }


def forced_env() -> dict:
    """服务端强制键：CLUSTER_TYPE 随 manager 所在集群形态（MANAGER_DEPLOY_CLUSTER_TYPE
    渲染注入），非法值回落 k8s；MODE 恒为 product（dev 代码挂载仅 CLI 部署语义）；
    MANAGER_PLANE_NS 为本服务所在 ns（集群内运行时，产品面跨 ns 定位管理面服务）。"""
    from manager_server.infrastructure.config import settings

    cluster_type = (settings.deploy_cluster_type or "k8s").strip().lower()
    if cluster_type not in ("k8s", "openshift"):
        cluster_type = "k8s"
    forced = {"CLUSTER_TYPE": cluster_type, "MODE": "product"}
    plane_ns = _detect_manager_plane_ns()
    if plane_ns:
        forced["MANAGER_PLANE_NS"] = plane_ns
    return forced


def parse_env_custom_text(text: str) -> dict:
    """解析用户粘贴的 .env.custom 全量文本（单行 KEY="value" / KEY=value）。

    跳过注释与空行；引号成对剥离；未识别行忽略（宽容导入）。多行跨行值不支持
    （校验层本身禁引号/换行注入）。键值白名单与合法性由 merge_env 统一把关。
    """
    result: dict[str, str] = {}
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if not key.isidentifier():
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        result[key] = value
    return result


def validate_env_value(key: str, value: str) -> str:
    """校验单个 env 值，返回归一化后的值；非法抛 ``ValueError``。"""
    text = str(value).strip()
    if UNSAFE_VALUE_CHARS_RE.search(text):
        raise ValueError(f"{key} 含非法字符（引号/反斜杠/换行）")
    if key in IMAGE_ENV_KEYS and not ENV_VALUE_RE.match(text):
        raise ValueError(f"{key} 镜像名非法: {text}")
    if key == "AGENT_MEMORY_VECTOR_INDEX" and text not in ("unknown", "true", "false"):
        raise ValueError("AGENT_MEMORY_VECTOR_INDEX 应为 unknown、true 或 false")
    if key == "AGENT_MEMORY_WORKLOAD" and text not in ("StatefulSet", "Deployment"):
        raise ValueError("AGENT_MEMORY_WORKLOAD 应为 StatefulSet 或 Deployment")
    if key == "AGENT_MEMORY_IMAGE" and text and not re.fullmatch(r"[A-Za-z0-9._:@/-]+", text):
        raise ValueError("AGENT_MEMORY_IMAGE 镜像名非法")
    if key == "AGENT_MEMORY_STORAGE_SIZE" and not re.fullmatch(r"[1-9][0-9]*(Mi|Gi|Ti)", text):
        raise ValueError("AGENT_MEMORY_STORAGE_SIZE 非法（如 4Gi）")
    if key in REPLICA_ENV_KEYS:
        if not text.isdigit() or int(text) < 1:
            raise ValueError(f"{key} 必须为正整数")
    if key == "WEB_TLS_VERIFY":
        text = text.lower()
        if text not in ("true", "false"):
            raise ValueError("WEB_TLS_VERIFY 仅支持 true/false")
    if key == "AGENT_RUNTIME_DEPLOY_MODE" and text not in VALID_DEPLOY_MODES:
        raise ValueError(f"AGENT_RUNTIME_DEPLOY_MODE 仅支持 {'/'.join(VALID_DEPLOY_MODES)}")
    if key == "DB_TYPE" and text not in VALID_DB_TYPES:
        raise ValueError(f"DB_TYPE 仅支持 {'/'.join(VALID_DB_TYPES)}")
    if key == "CLUSTER_API_SERVER" and not re.match(r"^https?://[A-Za-z0-9._:/-]+$", text):
        raise ValueError(f"CLUSTER_API_SERVER 须为 http(s) URL: {text}")
    if key == "CLUSTER_API_INSECURE" and text not in ("true", "false"):
        raise ValueError("CLUSTER_API_INSECURE 仅支持 true/false")
    return text


def overlay_deploy_env(defaults: dict, updates: dict) -> dict:
    """Identity 地址变更时，旧地址的 HTTP 许可不能传给新地址。"""
    merged = {**defaults, **updates}
    url = "GATEWAY_IDENTITY_CENTER_URL"
    allow = "GATEWAY_IDENTITY_CENTER_ALLOW_INSECURE_HTTP"
    if url in updates and updates[url] != defaults.get(url) and allow not in updates:
        merged.pop(allow, None)
    return merged


def merge_env(defaults: dict, overrides: dict) -> dict:
    """默认 env 与请求覆盖合并（白名单过滤 + 逐值校验）。

    输入源里的强制键（FORCED_ENV，如历史误存的 CLUSTER_TYPE/MODE）静默忽略——
    它们由服务端统一写死，不应因存量脏数据让后续任务创建失败。
    """
    merged: dict[str, str] = {}
    for source in (defaults or {}, overrides or {}):
        validated = {}
        for raw_key, raw_value in source.items():
            key = str(raw_key).strip().upper()
            if key in FORCED_KEY_NAMES:
                continue
            if key not in ALLOWED_ENV_KEYS:
                raise ValueError(f"不支持的配置键: {key}")
            if raw_value is None:
                continue
            validated[key] = validate_env_value(key, str(raw_value))
        merged = overlay_deploy_env(merged, validated)
    merged.update(forced_env())
    return merged


def validate_merged_env(env: dict, *, namespace: str) -> None:
    """跨字段一致性校验（对齐 var_handler.sh 语义）。"""
    if not namespace or not K8S_NS_RE.match(namespace) or len(namespace) > 63:
        raise ValueError(f"namespace 非法（K8s DNS label）: {namespace}")
    deploy_mode = env.get("AGENT_RUNTIME_DEPLOY_MODE", "routing")
    if deploy_mode not in VALID_DEPLOY_MODES:
        raise ValueError(f"AGENT_RUNTIME_DEPLOY_MODE 仅支持 {'/'.join(VALID_DEPLOY_MODES)}")
    # full/routing 均要求 AGENT_RUNTIME_IMAGE（resolve_deploy_mode_vars 语义）
    if not env.get("AGENT_RUNTIME_IMAGE"):
        raise ValueError("AGENT_RUNTIME_IMAGE 未配置（默认参数缺失，请先补全默认镜像清单）")
    # 外置 DB 必须有密码（resolve_db_vars：DB_PASSWORD > 类型对应 ROOT_PASSWORD）
    if env.get("DB_HOST"):
        db_type = env.get("DB_TYPE", "mariadb")
        password_keys = {
            "mariadb": ("DB_PASSWORD", "MARIADB_ROOT_PASSWORD"),
            "mysql": ("DB_PASSWORD", "MYSQL_ROOT_PASSWORD"),
            "postgresql": ("DB_PASSWORD", "POSTGRES_PASSWORD"),
        }
        candidates = password_keys.get(db_type, ("DB_PASSWORD",))
        if not any(env.get(k) for k in candidates):
            raise ValueError("外置数据库需配置 DB_PASSWORD（或对应类型的 root 密码）")
    # SANDBOX_TYPE=jiuwenbox 需要沙箱镜像；留空按 CLUSTER_TYPE 派生
    # （k8s→jiuwenbox、openshift→off，与 var_handler.sh resolve_sandbox_type_vars 同源，
    # 派生发生在 bash 侧，此处须提前按派生后语义校验才能在创建时给出明确 400）
    sandbox = env.get("SANDBOX_TYPE") or (
        "off" if str(env.get("CLUSTER_TYPE", "k8s")).lower() == "openshift" else "jiuwenbox"
    )
    if sandbox == "jiuwenbox" and not env.get("JIUWENBOX_IMAGE"):
        raise ValueError(
            "k8s 形态默认沙箱为 jiuwenbox（SANDBOX_TYPE 未设置时按 CLUSTER_TYPE 派生），"
            "需在默认参数中配置 JIUWENBOX_IMAGE，或显式设置 SANDBOX_TYPE=off"
        )


def build_env_custom(env: dict, *, namespace: str) -> str:
    """生成 deploy.sh 的 .env.custom 内容（KEY="value" 逐行）。"""
    lines = [f'NAMESPACE="{namespace}"']
    lines += [f'{key}="{value}"' for key, value in sorted(env.items())]
    return "\n".join(lines) + "\n"


def derive_db_connection(
    env: dict, *, tool_defaults: dict | None = None, namespace: str | None = None
) -> dict:
    """从合并 env 派生共享数据库连接信息。

    未显式配置的键回落 deploy 工具内置默认（global_vars.sh 的 DEPLOY_VARS，经
    ``tool_defaults`` 动态传入——与 deploy.sh 实际执行保持同一真源，避免硬编码
    副本漂移）；最终兜底为与 global_vars 当前值一致的常量，防 tool_defaults 缺失。
    内置实例所在 ns 随形态：k8s = default 共享；openshift = 任务目标 ns
    （BASE_SVC_NS 语义，resolve_builtin_svc_locations 本 ns 优先）。
    """
    defaults = tool_defaults or {}
    db_type = env.get("DB_TYPE") or defaults.get("DB_TYPE") or "mariadb"
    cluster_type = (env.get("CLUSTER_TYPE") or "k8s").lower()
    svc_ns = namespace if (cluster_type == "openshift" and namespace) else "default"
    default_host = f"{db_type}-headless.{svc_ns}"
    default_port = defaults.get("DB_PORT") or ("5432" if db_type == "postgresql" else "3306")
    default_user = defaults.get("DB_USER") or ("postgres" if db_type == "postgresql" else "root")
    root_password_keys = {
        "mariadb": "MARIADB_ROOT_PASSWORD",
        "mysql": "MYSQL_ROOT_PASSWORD",
        "postgresql": "POSTGRES_PASSWORD",
    }
    fallback_passwords = {"mariadb": "Root@123456", "mysql": "Root@123456", "postgresql": "Root@123456"}
    return {
        "db_type": db_type,
        "host": env.get("DB_HOST") or default_host,
        "port": int(env.get("DB_PORT") or default_port),
        "user": env.get("DB_USER") or default_user,
        "password": env.get("DB_PASSWORD")
        or env.get(root_password_keys[db_type], "")
        or defaults.get(root_password_keys[db_type], "")
        or fallback_passwords[db_type],
    }


def derive_product_databases(env: dict, *, namespace: str) -> list[dict]:
    """派生产品面所需预建库（对齐 resolve_module_db_vars：mysql/mariadb 按库隔离、
    postgresql 按 schema 隔离；用户显式设置的 *_DB_NAME 原样尊重）。"""
    db_type = env.get("DB_TYPE", "mariadb")
    if db_type == "postgresql":
        items = []
        for module in ("gateway", "web"):
            items.append(
                {
                    "database": env.get(f"{module.upper()}_DB_NAME") or module,
                    "schema": env.get(f"{module.upper()}_PG_SCHEMA") or namespace,
                }
            )
        return items
    return [
        {
            "database": env.get("GATEWAY_DB_NAME") or f"gateway_{namespace}",
            "schema": None,
        },
        {
            "database": env.get("WEB_DB_NAME") or f"web_{namespace}",
            "schema": None,
        },
    ]


def derive_instance_hosts(namespace: str) -> dict:
    """按命名空间推导实例注册 host（与前端 CreateInstanceModal 常量一致）。"""
    return {
        "gateway_host": f"http://jiuwenswarm-gateway.{namespace}:19000",
        "runtime_host": f"http://jiuwenswarm-agent-runtime.{namespace}:8091",
    }


def is_sensitive_key(key: str) -> bool:
    """键是否为密码/密钥类（注入侧剔除与掩码共用的判定）。"""
    return any(marker in key.upper() for marker in SENSITIVE_KEY_MARKERS)


def mask_sensitive_env(env: dict) -> dict:
    """API 响应用：密码/密钥类值替换为掩码（键含标记即掩码）。"""
    masked: dict[str, str] = {}
    for key, value in env.items():
        if is_sensitive_key(key) and value:
            masked[key] = "******"
        else:
            masked[key] = value
    return masked

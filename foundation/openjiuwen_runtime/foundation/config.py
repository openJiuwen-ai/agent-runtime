# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""Server Configuration"""
import logging
import os
import json
import tempfile
from typing import Optional, Literal
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field, model_validator

# 定义项目根目录
PROJECT_ROOT = Path(__file__).parents[3].resolve()

# 回退根目录名：Windows 下与 jiuwenswarm.runtime_work_dirs 的候选根命名一致；
# POSIX 共享 /tmp 上额外按 uid 隔离（见 _user_scoped_fallback_root）。
_FALLBACK_ROOT_NAME = "openjiuwen-runtime"


def _probe_writable(path: Path) -> None:
    """对目录做真实可写探测：写入并删除探测文件，不可写抛 OSError。

    mkdir 对「已存在」的目录只会吞 EEXIST 直接返回成功（POSIX 上尤其如此），
    「存在但无写权限」必须真实写一次才能暴露；探测文件名带 pid，避免截断或
    删除目录内恰巧同名的既有文件。
    """
    probe = path / f".openjiuwen-write-probe-{os.getpid()}"
    try:
        probe.write_text("", encoding="utf-8")
    finally:
        try:
            probe.unlink(missing_ok=True)
        except OSError:
            pass


def _user_scoped_fallback_root() -> Path:
    """回退根目录：系统临时目录下的 openjiuwen-runtime，按用户隔离。

    POSIX 共享 /tmp 上固定名目录可被他人预创建并被 exist_ok 静默复用（目录
    劫持面），加 uid 后缀隔离；Windows 的 gettempdir() 本身按用户隔离
    （%LOCALAPPDATA%\\Temp），保持原名。
    """
    if os.name == "nt":
        return Path(tempfile.gettempdir()) / _FALLBACK_ROOT_NAME
    return Path(tempfile.gettempdir()) / f"{_FALLBACK_ROOT_NAME}-{os.getuid()}"


def _mkdir_with_fallback(path: Path, label: str) -> Path:
    """创建配置目录；目录不可创建或不可写（OSError）时回退到系统临时目录。

    两类失败都触发回退：一是 mkdir 抛错（Windows 上「已存在但无写权限」的
    目录 CreateDirectory 返回 ERROR_ACCESS_DENIED，exist_ok=True 只吞
    FileExistsError，对此无效）；二是 mkdir 静默通过但写探测失败（POSIX 上
    「已存在但只读」的目录 mkdir 永远成功）。若让 import 期的 ``Settings()``
    构造失败，sidecar 会启动即退出，UI 只呈现「服务不可用」误导用户重试
    （BUG20261212437992：DEPLOY_DIR 指向无写权限的 ``D:\\tmp``）。
    """
    try:
        path.mkdir(parents=True, exist_ok=True)
        _probe_writable(path)
        return path
    except OSError as e:
        # tempfile.gettempdir() 自带候选探测，TEMP 本身不可写时会落回系统默认。
        root = _user_scoped_fallback_root()
        # 末级为空（如根路径）时退回用 label 命名，避免把回退根本身当目录用。
        fallback = root / (path.name or label.lower())
        try:
            fallback.mkdir(parents=True, exist_ok=True, mode=0o700)
            if os.name != "nt" and root.stat().st_uid != os.getuid():
                # 回退根被他人预占：视为不可用，走双失败路径（from e 保留原始异常链）。
                raise PermissionError(f"fallback root not owned by current user: {root}") from e
            _probe_writable(fallback)
        except OSError:
            # 系统临时目录也不可用：放弃创建，保留原路径交由运行时报错。
            logging.error(
                "[config] %s=%s 创建失败(%s: %s)，且系统临时目录 %s 不可用",
                label, path, type(e).__name__, e, fallback.parent,
            )
            return path
        logging.warning(
            "[config] %s=%s 无写权限(%s: %s)，已回退到 %s",
            label, path, type(e).__name__, e, fallback,
        )
        return fallback


class Settings(BaseSettings):
    # --------------------------
    # 【基础配置】
    # --------------------------
    RUNTIME_DB_TYPE: Literal["mysql", "mariadb", "sqlite", "gaussdb", "opengauss"] = Field(
        default="sqlite", env="RUNTIME_DB_TYPE"
    )

    # --------------------------
    # 【MySQL RUNTIME_DB_TYPE=mysql 时必选）
    # --------------------------
    RUNTIME_DB_HOST: Optional[str] = Field(default=None, env="RUNTIME_DB_HOST")
    RUNTIME_DB_PORT: Optional[int] = Field(default=None, env="RUNTIME_DB_PORT")
    RUNTIME_DB_USER: Optional[str] = Field(default=None, env="RUNTIME_DB_USER")
    RUNTIME_DB_PASSWORD: Optional[str] = Field(default=None, env="RUNTIME_DB_PASSWORD")
    RUNTIME_DB_NAME: Optional[str] = Field(default=None, env="RUNTIME_DB_NAME")

    # SQLAlchemy 连接池默认值（亦支持 DB_POOL_SIZE / DB_MAX_OVERFLOW / DB_POOL_TIMEOUT 别名）
    RUNTIME_DB_POOL_SIZE: int = Field(default=2, env="RUNTIME_DB_POOL_SIZE")
    RUNTIME_DB_MAX_OVERFLOW: int = Field(default=20, env="RUNTIME_DB_MAX_OVERFLOW")
    RUNTIME_DB_POOL_TIMEOUT: int = Field(default=30, env="RUNTIME_DB_POOL_TIMEOUT")

    # --------------------------
    # 【服务配置】
    # --------------------------
    IP: Optional[str] = Field(default=None, env="IP")
    LOWCODE_IMAGE: Optional[str] = Field(default=None, env="LOWCODE_IMAGE")

    # 可选配置
    DEPLOY_DIR: str = Field(default="/tmp/deploys", env="DEPLOY_DIR")
    DIST_DIR: str = Field(default="/tmp/dist", env="DIST_DIR")
    HOST: str = Field(default="0.0.0.0", env="HOST")
    PORT: int = Field(default=8186, env="PORT")
    UV_EXTRA_ARGS: str = Field(default="", env="UV_EXTRA_ARGS")
    DEPLOY_TYPE: Literal["subprocess", "docker", "k8s"] = Field(default="subprocess", env="DEPLOY_TYPE")
    MODE: Literal["dev", "product"] = Field(default="product", env="MODE")
    KUBECONFIG: str = Field(default="", env="KUBECONFIG")
    K8S_DEFAULT_CONFIG_PATH: str = Field(default="", env="K8S_DEFAULT_CONFIG_PATH")

    # ========================
    # 内置 对象
    # ========================
    deploy_path: Path | None = None
    dist_path: Path | None = None

    def _server_env_file_present(self) -> bool:
        env_file = self.model_config.get("env_file")
        return bool(env_file and Path(env_file).exists())

    # ========================
    # MySQL 动态必选校验
    # ========================
    @model_validator(mode="after")
    def check_mysql_required(self) -> "Settings":
        if not self._server_env_file_present():
            return self
        if self.RUNTIME_DB_TYPE in {"mysql", "mariadb", "gaussdb", "opengauss"}:
            missing = []
            if not self.RUNTIME_DB_HOST:
                missing.append("RUNTIME_DB_HOST")
            if not self.RUNTIME_DB_PORT:
                missing.append("RUNTIME_DB_PORT")
            if not self.RUNTIME_DB_USER:
                missing.append("RUNTIME_DB_USER")
            if not self.RUNTIME_DB_PASSWORD:
                missing.append("RUNTIME_DB_PASSWORD")
            if not self.RUNTIME_DB_NAME:
                missing.append("RUNTIME_DB_NAME")

            if missing:
                msg = (
                    "When RUNTIME_DB_TYPE is mysql/mariadb/gaussdb/opengauss, "
                    "the following fields are required: "
                    f"{', '.join(missing)}"
                )
                raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def check_runtime_required(self) -> "Settings":
        if not self._server_env_file_present():
            return self
        missing = []
        if not self.IP:
            missing.append("IP")

        if self.DEPLOY_TYPE in {"docker", "k8s"} and not self.LOWCODE_IMAGE:
            missing.append("LOWCODE_IMAGE")

        if missing:
            deploy_type = self.DEPLOY_TYPE
            raise ValueError(
                f"Missing required runtime settings for DEPLOY_TYPE={deploy_type}: {', '.join(missing)}"
            )

        return self

    # ========================
    # 路径校验：相对目录 → 项目根目录绝对路径 + 自动创建
    # ========================
    @model_validator(mode="after")
    def resolve_and_create_paths(self) -> "Settings":
        """
        如果 DEPLOY_DIR / DIST_DIR 是相对路径，自动拼接为项目根目录的绝对路径
        并自动创建目录（避免运行时报错）
        """
        # 处理 DEPLOY_DIR
        self.deploy_path = Path(self.DEPLOY_DIR)
        if not self.deploy_path.is_absolute():
            self.deploy_path = PROJECT_ROOT / self.deploy_path

        # 处理 DIST_DIR
        self.dist_path = Path(self.DIST_DIR)
        if not self.dist_path.is_absolute():
            self.dist_path = PROJECT_ROOT / self.dist_path

        # 自动创建目录；目录无写权限时回退到系统临时目录，避免 import 期
        # PermissionError 炸掉进程（sidecar 启动即退，UI 呈现「服务不可用」）。
        self.deploy_path = _mkdir_with_fallback(self.deploy_path, "DEPLOY_DIR")
        self.dist_path = _mkdir_with_fallback(self.dist_path, "DIST_DIR")

        # 以最终生效路径（含回退后的路径）写回；与 .env 中键名一致，保持大写属性名（Pydantic 字段）
        object.__setattr__(
            self,
            "DEPLOY_DIR",
            str(self.deploy_path.resolve()),
        )
        object.__setattr__(
            self,
            "DIST_DIR",
            str(self.dist_path.resolve()),
        )

        return self

    def get_k8s_defaults(self) -> dict:
        """读取 K8s 默认配置 JSON 文件，返回参数字典。"""
        if not self.K8S_DEFAULT_CONFIG_PATH:
            return {}
        config_path = Path(self.K8S_DEFAULT_CONFIG_PATH)
        if not config_path.is_absolute():
            config_path = PROJECT_ROOT / config_path
        if not config_path.exists():
            return {}
        try:
            defaults = json.loads(config_path.read_text(encoding="utf-8"))
            return defaults
        except (json.JSONDecodeError, TypeError) as e:
            return {}


    # 自动从 .env 读取
    model_config = SettingsConfigDict(
        env_file=os.path.join(PROJECT_ROOT, "server/.env"),
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore"
    )

# 初始化配置
settings = Settings()

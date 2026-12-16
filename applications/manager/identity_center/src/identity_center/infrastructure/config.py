"""身份服务运行时配置（从 .env / 环境变量加载，前缀 IDENTITY_）。"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


def _resolve_env_files() -> tuple[str | Path, ...]:
    """解析 applications/manager/.env（管理面统一配置文件）。"""
    manager_dir = Path(__file__).resolve().parents[4]
    env_file = manager_dir / ".env"
    return (env_file,) if env_file.is_file() else ()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_resolve_env_files() or None,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ---- HTTP ----
    rest_host: str = Field(default="0.0.0.0", validation_alias="IDENTITY_REST_HOST")
    rest_port: int = Field(default=8770, validation_alias="IDENTITY_REST_PORT")

    # Reuse the existing Manager Server target for directory-management checks.
    manager_base_url: str = Field(default="", validation_alias="MANAGER_WEB_PROXY_TARGET")

    # ---- 数据库（独立身份库；DBHandler 抽象，sqlite/mysql/postgresql 通用）----
    db_type: str = Field(default="sqlite", validation_alias="IDENTITY_DB_TYPE")
    sqlite_path: str = Field(default="identity.db", validation_alias="IDENTITY_SQLITE_PATH")
    db_host: str = Field(default="127.0.0.1", validation_alias="IDENTITY_DB_HOST")
    db_port: int = Field(default=3306, validation_alias="IDENTITY_DB_PORT")
    db_user: str = Field(default="root", validation_alias="IDENTITY_DB_USER")
    db_password: str = Field(default="root", validation_alias="IDENTITY_DB_PASSWORD")
    db_name: str = Field(default="identity", validation_alias="IDENTITY_DB_NAME")
    pg_schema: str = Field(default="public", validation_alias="IDENTITY_PG_SCHEMA")

    # ---- JWT（RS256：私钥签发，资源服务器用公钥验签）----
    # 重构:统一去旧名 jiuwenclaw→openjiuwen;跨服务契约,manager_server 须用同一 issuer/audience 验签
    jwt_issuer: str = Field(default="openjiuwen-identity", validation_alias="IDENTITY_JWT_ISSUER")
    jwt_audience: str = Field(default="openjiuwen", validation_alias="IDENTITY_JWT_AUDIENCE")
    access_ttl_seconds: int = Field(default=1800, validation_alias="IDENTITY_ACCESS_TTL")
    refresh_ttl_seconds: int = Field(default=7 * 24 * 3600, validation_alias="IDENTITY_REFRESH_TTL")
    # JWT 签名密钥轮换周期（秒）。默认 0=关闭轮换（多副本/旧消费方安全）；
    # 开启（>0）后 active 钥超过该时长自动轮换新钥，旧钥保留
    # （rotation + access TTL + 余量）重叠窗口内仍由 JWKS 公布、可验签。
    # 开启轮换前须确认所有消费方已按 kid 从 /v1/auth/jwks 选钥（含 manager-server）。
    jwt_rotation_seconds: int = Field(
        default=0, ge=0, validation_alias="IDENTITY_JWT_ROTATION_SECONDS"
    )
    # 多副本 active 密钥周期刷新（秒）：所有副本周期重读共享密钥库，保证
    # 任一副本轮换后其余副本跟随签发新钥，避免旧副本持续用过期钥签发。
    # 轮换关闭时刷新为无操作，仅重新读取同一行。
    jwt_key_refresh_seconds: int = Field(
        default=60, ge=10, validation_alias="IDENTITY_JWT_KEY_REFRESH_SECONDS"
    )
    # JWT 签名密钥落身份库(表 auth_jwt_signing_key,生成一次→落库→多副本读同一行)。

    # ---- 企业用户登录：以下三项需同时填写；不使用时全部留空 ----
    sso_server_url: str = Field(default="", validation_alias="IDENTITY_SSO_SERVER_URL")
    sso_login_client_id: str = Field(default="", validation_alias="IDENTITY_SSO_LOGIN_CLIENT_ID")
    sso_token_audience: str = Field(default="", validation_alias="IDENTITY_SSO_TOKEN_AUDIENCE")

    # File connections take precedence; legacy single-connection envs remain supported.
    federation_config_file: str | None = Field(default=None, validation_alias="IDENTITY_FEDERATION_CONFIG_FILE")
    # ---- 联合认证：配置 Issuer 后启用 OIDC，沿用现有 state / code 表 ----
    federation_oidc_issuer: str = Field(default="", validation_alias="IDENTITY_FEDERATION_OIDC_ISSUER")
    federation_oidc_client_id: str = Field(default="", validation_alias="IDENTITY_FEDERATION_OIDC_CLIENT_ID")
    federation_oidc_flow: Literal["server_code", "browser_pkce"] = Field(
        default="server_code", validation_alias="IDENTITY_FEDERATION_OIDC_FLOW"
    )
    federation_oidc_client_secret: SecretStr | None = Field(
        default=None, validation_alias="IDENTITY_FEDERATION_OIDC_CLIENT_SECRET"
    )
    federation_oidc_redirect_uri: str = Field(default="", validation_alias="IDENTITY_FEDERATION_OIDC_REDIRECT_URI")
    # Optional overrides for customer CA and access-token audience.
    federation_oidc_ca_bundle: str | None = Field(default=None, validation_alias="IDENTITY_FEDERATION_OIDC_CA_BUNDLE")
    federation_oidc_audience: str = Field(
        default="egress_gateway", validation_alias="IDENTITY_FEDERATION_OIDC_AUDIENCE"
    )

    @property
    def federation_oidc_enabled(self) -> bool:
        values = (
            self.sso_server_url,
            self.sso_login_client_id,
            self.sso_token_audience,
            self.federation_oidc_issuer,
        )
        return any(value.strip() for value in values)

    @property
    def federation_oidc_connection_id(self) -> str:
        return "keycloak"

    @property
    def federation_oidc_organization_id(self) -> str:
        return "federated-keycloak"

    @property
    def federation_oidc_name(self) -> str:
        return "Keycloak"

    federation_demo_enabled: bool = Field(
        default=False,
        validation_alias="IDENTITY_FEDERATION_DEMO_ENABLED",
    )
    federation_public_path_prefix: str = Field(
        default="/idp",
        validation_alias="IDENTITY_FEDERATION_PUBLIC_PATH_PREFIX",
    )
    federation_request_ttl_seconds: int = Field(
        default=300,
        validation_alias="IDENTITY_FEDERATION_REQUEST_TTL",
    )
    federation_code_ttl_seconds: int = Field(
        default=60,
        validation_alias="IDENTITY_FEDERATION_CODE_TTL",
    )
    federation_demo_admin_group: str = Field(
        default="enterprise-admins",
        validation_alias="IDENTITY_FEDERATION_DEMO_ADMIN_GROUP",
    )
    # 外部 groups → 租户 org 映射（多部门租户模型）。开启后，OIDC 连接返回的部门组
    # （如 jiuwen_finance/jiuwen_risk）落成本地 org + 成员关系，tenant_id 取首个部门组；
    # 角色组（出现在 role_mappings 的 claim_value 中）不建 org。默认关=行为与现状一致。
    federation_tenant_groups_enabled: bool = Field(
        default=False,
        validation_alias="IDENTITY_FEDERATION_TENANT_GROUPS_ENABLED",
    )

    # ---- 引导播种 ----
    seed_admin: bool = Field(default=True, validation_alias="IDENTITY_SEED_ADMIN")
    seed_user1: bool = Field(default=True, validation_alias="IDENTITY_SEED_USER1")
    admin_password: str | None = Field(default=None, validation_alias="IDENTITY_ADMIN_PASSWORD")
    user1_password: str | None = Field(default=None, validation_alias="IDENTITY_USER1_PASSWORD")

    @property
    def host(self) -> str:
        return self.rest_host

    @property
    def port(self) -> int:
        return self.rest_port


settings = Settings()

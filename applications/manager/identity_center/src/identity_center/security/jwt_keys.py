"""JWT 签名密钥（RS256）：多密钥落库自举 + 定时轮换 + JWKS 公布。

- 密钥表 ``auth_jwt_signing_key`` 一行一钥（``key_id`` 即 JWT header 的 ``kid``）。
- 启动时（``load_signing_key``）：无钥则生成 RSA-2048 落库；已有但超过
  ``IDENTITY_JWT_ROTATION_SECONDS`` 未轮换则签发新钥并置为 active；**旧钥保留
  （rotation + access TTL + 余量）重叠窗口**，窗口内仍由 JWKS 公布、可验签，
  窗口外不再公布（此时按 TTL 旧 token 也已过期）。
- ``/v1/auth/jwks`` 公布所有窗口内公钥（JWKS，含 kid）；``/v1/auth/public_key``
  继续返回 active 公钥 PEM（兼容单钥消费方）。
- 多副本一致：DB 即共享密钥库；每个副本按 ``IDENTITY_JWT_KEY_REFRESH_SECONDS``
  周期重读（``refresh_signing_keys``），任一副本轮换后其余副本跟随，避免旧副本
  持续用即将退场的旧钥签发。
"""

from __future__ import annotations

import base64
import hashlib
import re
from dataclasses import dataclass
from datetime import UTC
from typing import Any

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from openjiuwen_runtime.foundation.db.handler import DBHandler

from identity_center.infrastructure.config import settings
from identity_center.infrastructure.logger import get_logger
from identity_center.infrastructure.utils import utc_now
from identity_center.models.identity_models import AUTH_JWT_SIGNING_KEY_TABLE_DEF

_log = get_logger(__name__)

_TABLE = AUTH_JWT_SIGNING_KEY_TABLE_DEF.table_name
_ALG = "RS256"
_VERSION = "v1"
_RETIRE_MARGIN_SECONDS = 60
_KID_PATTERN = re.compile(r"^(?:k|key)(\d+)$")

# 进程内缓存（启动时由 load_signing_key 填充）：kid → 密钥行；_ACTIVE_KID 用于签发。
_KEYS: dict[str, JwtSigningKey] = {}
_ACTIVE_KID: str | None = None


@dataclass(frozen=True)
class JwtSigningKey:
    key_id: str
    key_version: str
    private_pem: bytes
    public_pem: bytes
    fingerprint: str


def _generate_keypair() -> tuple[bytes, bytes]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    pub_pem = key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return priv_pem, pub_pem


def _row_to_key(row: object) -> JwtSigningKey:
    return JwtSigningKey(
        key_id=str(getattr(row, "key_id", "")),
        key_version=str(getattr(row, "key_version", _VERSION)),
        private_pem=str(getattr(row, "private_key", "")).encode("utf-8"),
        public_pem=str(getattr(row, "public_key", "")).encode("utf-8"),
        fingerprint=str(getattr(row, "fingerprint", "")),
    )


def _next_key_id(existing: list[str]) -> str:
    """下一个 kid：现有数字后缀 +1；无数字后缀（如旧 'default'）按 k1 起算。"""
    highest = 0
    for key_id in existing:
        match = _KID_PATTERN.match(key_id)
        if match:
            highest = max(highest, int(match.group(1)))
    return f"k{highest + 1}"


def _retention_seconds() -> int:
    """旧钥保留窗口：轮换周期 + access TTL + 余量（窗口内仍可验签）。"""
    return int(settings.jwt_rotation_seconds) + int(settings.access_ttl_seconds) + _RETIRE_MARGIN_SECONDS


async def _mint_key(handler: DBHandler, key_id: str) -> JwtSigningKey:
    priv_pem, pub_pem = _generate_keypair()
    fingerprint = hashlib.sha256(pub_pem).hexdigest()
    now = utc_now()
    await handler.create(
        _TABLE,
        {
            "key_id": key_id,
            "sign_alg": _ALG,
            "private_key": priv_pem.decode("utf-8"),
            "public_key": pub_pem.decode("utf-8"),
            "key_version": _VERSION,
            "fingerprint": fingerprint,
            "created_at": now,
            "updated_at": now,
        },
    )
    _log.info(
        "[jwt] minted signing key",
        key_id=key_id,
        version=_VERSION,
        fp=fingerprint[:16],
    )
    return JwtSigningKey(key_id, _VERSION, priv_pem, pub_pem, fingerprint)


async def ensure_signing_keys(handler: DBHandler) -> str:
    """读取全部密钥；缺失/超期则签发新钥；返回 active kid（幂等，并发安全）。"""
    global _ACTIVE_KID
    rows = await handler.list_records(_TABLE, {}, limit=100, offset=0, order_by=[("created_at", False)])
    if not rows:
        key = await _mint_key(handler, "k1")
        _ACTIVE_KID = key.key_id
        return key.key_id
    newest = rows[-1]
    created_at = _as_utc(getattr(newest, "created_at", None))
    rotation = settings.jwt_rotation_seconds
    if (
        rotation > 0
        and created_at is not None
        and (utc_now() - created_at).total_seconds() > rotation
    ):
        next_id = _next_key_id([str(getattr(row, "key_id", "")) for row in rows])
        try:
            await _mint_key(handler, next_id)
        except Exception as exc:  # noqa: BLE001 — 并发下另一副本已抢先建好新钥 → 回读取最新
            _log.info("[jwt] concurrent key mint raced; re-reading latest", err=type(exc).__name__)
        rows = await handler.list_records(
            _TABLE, {}, limit=100, offset=0, order_by=[("created_at", False)]
        )
        newest = rows[-1]
    _ACTIVE_KID = str(getattr(newest, "key_id", ""))
    return _ACTIVE_KID


async def load_signing_key(handler: DBHandler) -> JwtSigningKey:
    """启动时调用：落库自举 + 轮换检查 + 填充进程缓存。"""
    global _KEYS, _ACTIVE_KID
    await ensure_signing_keys(handler)
    rows = await handler.list_records(_TABLE, {}, limit=100, offset=0, order_by=[("created_at", False)])
    cutoff = utc_now().timestamp() - _retention_seconds()
    _KEYS = {}
    for row in rows:
        kid = str(getattr(row, "key_id", ""))
        created_at = _as_utc(getattr(row, "created_at", None))
        # The active key is always published; retention only trims older non-active keys
        # (their tokens are past TTL anyway).
        if (
            created_at is not None
            and created_at.timestamp() < cutoff
            and kid != _ACTIVE_KID
        ):
            continue
        _KEYS[kid] = _row_to_key(row)
    if _ACTIVE_KID not in _KEYS:
        # Fallback: the active key row vanished (e.g. deleted) - mint a fresh key.
        next_id = _next_key_id([str(getattr(row, "key_id", "")) for row in rows])
        key = await _mint_key(handler, next_id)
        _KEYS[key.key_id] = key
        _ACTIVE_KID = key.key_id
    _log.info(
        "[jwt] loaded signing keys",
        active=_ACTIVE_KID,
        count=len(_KEYS),
    )
    return _KEYS[_ACTIVE_KID]


async def refresh_signing_keys(handler: DBHandler) -> None:
    """Periodic replica-side refresh: re-read the shared key store and re-sync the cache.

    All replicas share the DB key store; a long-running process that never re-reads
    it would keep signing with a retired active key after a peer rotates. This runs
    on every replica every ``IDENTITY_JWT_KEY_REFRESH_SECONDS`` (no-op when rotation
    is disabled — it re-reads the same rows).
    """
    await load_signing_key(handler)


def _as_utc(value: Any):

    if value is None or getattr(value, "tzinfo", None) is not None:
        return value
    return value.replace(tzinfo=UTC)


def active_kid() -> str:
    """签发用 active 密钥 id（JWT header 的 kid）。"""
    if _ACTIVE_KID is None:
        raise RuntimeError("JWT signing key not loaded; call load_signing_key(handler) at startup")
    return _ACTIVE_KID


def private_pem() -> bytes:
    if _ACTIVE_KID is None or _ACTIVE_KID not in _KEYS:
        raise RuntimeError("JWT signing key not loaded; call load_signing_key(handler) at startup")
    return _KEYS[_ACTIVE_KID].private_pem


def public_pem() -> bytes:
    if _ACTIVE_KID is None or _ACTIVE_KID not in _KEYS:
        raise RuntimeError("JWT signing key not loaded; call load_signing_key(handler) at startup")
    return _KEYS[_ACTIVE_KID].public_pem


def public_pem_for(key_id: str | None) -> bytes:
    """按 kid 取窗口内公钥 PEM；未知 kid 抛 PyJWTError（供验签方 fail-closed）。"""
    key = _KEYS.get(key_id or "")
    if key is None:
        raise jwt.InvalidKeyError(f"JWT signing key not found: {key_id!r}")
    return key.public_pem


def _b64url_int(value: int) -> str:
    raw = value.to_bytes(max(1, (value.bit_length() + 7) // 8), "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def jwk_set() -> dict[str, Any]:
    """JWKS：公布保留窗口内全部公钥（含 kid），供消费方按 kid 验签。"""
    keys = []
    for key_id, key in _KEYS.items():
        try:
            public = serialization.load_pem_public_key(key.public_pem)
        except Exception as exc:  # noqa: BLE001 — 单钥解析失败只跳过该钥，不影响其余公布
            _log.warning("[jwt] jwks skipped unparseable key", key_id=key_id, err=type(exc).__name__)
            continue
        if not isinstance(public, rsa.RSAPublicKey):
            continue
        numbers = public.public_numbers()
        keys.append(
            {
                "kty": "RSA",
                "kid": key_id,
                "use": "sig",
                "alg": _ALG,
                "n": _b64url_int(numbers.n),
                "e": _b64url_int(numbers.e),
            }
        )
    return {"keys": keys}


__all__ = [
    "JwtSigningKey",
    "active_kid",
    "ensure_signing_keys",
    "jwk_set",
    "load_signing_key",
    "private_pem",
    "public_pem",
    "public_pem_for",
    "refresh_signing_keys",
]

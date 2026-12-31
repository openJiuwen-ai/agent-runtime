"""Transport and fingerprint checks for fetching the Identity JWT public key."""

import hashlib

import pytest

from manager_server.infrastructure.config import settings
from manager_server.security import jwt_verify

PEM = b"-----BEGIN PUBLIC KEY-----\nc2VjcmV0\n-----END PUBLIC KEY-----\n"


def _set_key_settings(monkeypatch, url, sha256="", allow_http=False, ca_file=""):
    monkeypatch.setattr(settings, "identity_public_key_url", url)
    monkeypatch.setattr(settings, "identity_public_key_sha256", sha256)
    monkeypatch.setattr(settings, "identity_public_key_allow_insecure_http", allow_http)
    monkeypatch.setattr(settings, "identity_public_key_ca_file", ca_file)


def _install_fake_client(monkeypatch, content=PEM):
    captured = []

    class FakeResponse:
        content = PEM

        @staticmethod
        def raise_for_status():
            return None

    class FakeClient:
        def __init__(self, **kwargs):
            captured.append(kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url):
            FakeResponse.content = content
            return FakeResponse()

    monkeypatch.setattr(jwt_verify.httpx, "AsyncClient", FakeClient)
    return captured


def test_http_key_url_requires_fingerprint_or_explicit_opt_in(monkeypatch):
    _set_key_settings(monkeypatch, "http://jiuwenswarm-identity:8770/v1/auth/public_key")
    with pytest.raises(ValueError, match="must use https"):
        jwt_verify.validate_public_key_source()

    _set_key_settings(
        monkeypatch,
        "http://jiuwenswarm-identity:8770/v1/auth/public_key",
        allow_http=True,
    )
    jwt_verify.validate_public_key_source()

    _set_key_settings(
        monkeypatch,
        "http://jiuwenswarm-identity:8770/v1/auth/public_key",
        sha256=hashlib.sha256(PEM).hexdigest(),
    )
    jwt_verify.validate_public_key_source()


def test_invalid_fingerprint_and_url_are_rejected(monkeypatch):
    _set_key_settings(monkeypatch, "https://identity.example/v1/auth/public_key", sha256="abcd")
    with pytest.raises(ValueError, match="64-character"):
        jwt_verify.validate_public_key_source()
    _set_key_settings(monkeypatch, "ftp://identity.example/v1/auth/public_key")
    with pytest.raises(ValueError, match="http\\(s\\) URL"):
        jwt_verify.validate_public_key_source()


@pytest.mark.asyncio
async def test_fetch_verifies_sha256_and_uses_ca_file(monkeypatch):
    digest = hashlib.sha256(PEM).hexdigest()
    colon_digest = ":".join(digest[i:i + 2] for i in range(0, len(digest), 2)).upper()
    _set_key_settings(
        monkeypatch,
        "https://identity.example/v1/auth/public_key",
        sha256=colon_digest,
        ca_file="/etc/jiuwenswarm/identity-ca.crt",
    )
    captured = _install_fake_client(monkeypatch)
    assert await jwt_verify._fetch_public_pem() == PEM  # pylint: disable=protected-access
    assert captured[0]["verify"] == "/etc/jiuwenswarm/identity-ca.crt"


@pytest.mark.asyncio
async def test_fetch_rejects_fingerprint_mismatch(monkeypatch):
    _set_key_settings(
        monkeypatch,
        "https://identity.example/v1/auth/public_key",
        sha256="0" * 64,
    )
    _install_fake_client(monkeypatch)
    with pytest.raises(jwt_verify.PublicKeyUnavailableError, match="fingerprint mismatch"):
        await jwt_verify._fetch_public_pem()  # pylint: disable=protected-access


@pytest.mark.asyncio
async def test_fetch_rejects_plain_http_before_network(monkeypatch):
    _set_key_settings(monkeypatch, "http://identity.example/v1/auth/public_key")

    def fail_client(**kwargs):
        raise AssertionError("must not create HTTP client for insecure URL")

    monkeypatch.setattr(jwt_verify.httpx, "AsyncClient", fail_client)
    with pytest.raises(ValueError, match="must use https"):
        await jwt_verify._fetch_public_pem()  # pylint: disable=protected-access

"""Provision the AgentServer test namespace credential without exposing it in config_sync."""

import base64
import hashlib
import json
import secrets
import subprocess
import sys

TOKEN_NAME = "jiuwenswarm-agent-rpc"
TOKEN_KEY = "JIUWENSWARM_AGENT_RPC_TOKEN"
NAME = TOKEN_NAME + "-verifier"
KEY = "JIUWENSWARM_AGENT_RPC_TOKEN_SHA256"


def needs_rpc_secret(env: dict | None) -> bool:
    env = env or {}
    if KEY in env or TOKEN_KEY in env:
        raise ValueError("Use the namespace Secret, never put a service token in --agent-env")
    return str(env.get("AGENT_HTTP_ENABLED", "")).lower() in {"true", "1", "yes", "on"}


def _get_or_create(namespace: str, name: str, key: str, value: str) -> bytes:
    command = ["kubectl", "--namespace", namespace]
    get = [*command, "get", "secret", name, "--ignore-not-found", "-o", "json"]
    raw = subprocess.check_output(get, timeout=30)
    if not raw.strip():
        manifest = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": name},
                    "stringData": {key: value}}
        # Re-read the winning Secret if another deployment created it concurrently.
        subprocess.run([*command, "create", "-f", "-"], input=json.dumps(manifest).encode(),
                       capture_output=True, timeout=30, check=False)
        raw = subprocess.check_output(get, timeout=30)
    try:
        data = json.loads(raw)["data"]
        if len(data) != 1:
            raise ValueError
        return base64.b64decode(data[key], validate=True)
    except (KeyError, TypeError, ValueError):
        raise RuntimeError(f"Missing or invalid AgentServer Secret {namespace}/{name}") from None


def ensure_rpc_secret(namespace: str) -> None:
    """Keep the client credential usable for test calls. Only NAME goes into Pods."""
    if not namespace:
        raise ValueError("AgentServer namespace is required")
    token = _get_or_create(namespace, TOKEN_NAME, TOKEN_KEY, secrets.token_hex(32))
    if len(token) < 32 or not all(33 <= b <= 126 for b in token):
        raise RuntimeError("Invalid AgentServer RPC token")
    digest = hashlib.sha256(token).hexdigest()
    if _get_or_create(namespace, NAME, KEY, digest) != digest.encode():
        raise RuntimeError("AgentServer RPC verifier does not match the token")


if __name__ == "__main__":
    ensure_rpc_secret(sys.argv[1])

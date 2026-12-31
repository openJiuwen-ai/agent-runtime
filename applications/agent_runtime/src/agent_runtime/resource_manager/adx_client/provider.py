"""ADX lifecycle, ownership checks and ingress health probes."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import time
import uuid
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from ...errors import DeployFailed
from ..models import PodDeployInfo, PodInfo
from .config import (
    AdxVolumeMapping,
    has_control,
    normalize_https_url,
    parse_volume_map,
    positive_float,
    valid_identifier,
    validate_env_sources_dir,
    validate_token,
    volume_spec_conflict,
)
from .template import (
    AGENT_RPC_BEARER_ENV,
    DeployPlan,
    PvcMount,
    adx_health_path,
    resolve_deploy_env,
    translate_pod_spec,
)

logger = logging.getLogger("agent_runtime.resource_manager.adx")

DEFAULT_NAMESPACE = "default"
DEFAULT_NAME_PREFIX = "agentserver"
DEFAULT_REQUEST_TIMEOUT = 30.0
DEFAULT_HEALTH_PROBE_TIMEOUT = 3.0
# deploy 总预算 = ready_timeout - 注册预留（给上层 REGISTER 留余量；follower 等待
# 上界是 ready_timeout + 10s，预留 5s 足够覆盖一次 Redis REGISTER）。
REGISTER_RESERVE_SECONDS = 5.0
_CREATE_MIN_ATTEMPTS_BUDGET = 0.5

API_BASE_PATH = "/api/environment/v1"

# 入口（Ingress→Relay）自身可能生成的状态码集合：这些状态不能证明请求到达应用，
# 探活时一律按「来源不明/入口故障」上抛重试，不计应用健康失败。
INGRESS_ERROR_STATUSES = frozenset({400, 401, 403, 404, 409, 426, 429, 502, 503, 504})

_UNCERTAIN_CREATES_MAX = 64


def _decode_envelope(resp: httpx.Response, *, what: str) -> Any:
    """解包管理面成功响应：``{code, message, data}``，``data`` 为 Base64 JSON。"""
    try:
        payload = resp.json()
    except ValueError as exc:
        raise DeployFailed(
            f"adx {what}: non-JSON success response (HTTP {resp.status_code})"
        ) from exc
    if not isinstance(payload, dict):
        raise DeployFailed(f"adx {what}: invalid success response shape")
    code = payload.get("code", resp.status_code)
    if isinstance(code, int) and code >= 400:
        detail = _format_error(_parse_error_detail(resp))
        raise DeployFailed(f"adx {what}: envelope code {code}: {detail}")
    raw = payload.get("data")
    if raw is None or raw == "":
        return None
    if isinstance(raw, str):
        try:
            decoded = base64.b64decode(raw)
            return json.loads(decoded)
        except (ValueError, TypeError) as exc:
            raise DeployFailed(f"adx {what}: malformed response data: {exc}") from exc
    return raw


def _parse_error_detail(resp: httpx.Response) -> dict[str, Any]:
    """提取 ADX 稳定错误契约字段（永不抛异常；非结构化响应只保留状态）。"""
    try:
        payload = resp.json()
    except ValueError:
        payload = None
    error = payload.get("error") if isinstance(payload, dict) else None
    detail = error if isinstance(error, dict) else {}
    # Never include the backend message. It can contain workload environment values.
    fields = ("code", "retry", "outcome", "requestId", "environmentId")
    out: dict[str, Any] = {key: str(detail.get(key) or "") for key in fields}
    out["status"] = resp.status_code
    out["requestId"] = out["requestId"] or resp.headers.get("x-request-id", "")
    return out


def _format_error(detail: dict[str, Any]) -> str:
    return (
        f"status={detail.get('status')} code={detail.get('code') or '-'} "
        f"retry={detail.get('retry') or '-'} outcome={detail.get('outcome') or '-'} "
        f"request_id={detail.get('requestId') or '-'} "
        f"environment_id={detail.get('environmentId') or '-'}"
    )


def _confirmed_not_found(detail: dict[str, Any]) -> bool:
    """仅管理面结构化确认的 404 NOT_FOUND 才视为「资源确实不存在」。"""
    return detail.get("status") == 404 and detail.get("code") == "NOT_FOUND"


def _attach_owner(exc: BaseException, pod_id: str, namespace: str) -> None:
    """给异常挂上可补偿的 Environment 身份（仅归属已确认时调用）。"""
    for attr, value in (("pod_id", pod_id), ("namespace", namespace)):
        try:
            setattr(exc, attr, value)
        except Exception:  # noqa: BLE001 - 个别异常类型不可写属性
            pass


class AdxPodClient:
    """K8sPodClient 的 ADX Environment 实现（deploy_mode=adx）。"""

    def __init__(
        self,
        *,
        api_url: str,
        ingress_url: str,
        api_key: str,
        ingress_key: str,
        namespace: str = DEFAULT_NAMESPACE,
        name_prefix: str = DEFAULT_NAME_PREFIX,
        request_timeout: float = DEFAULT_REQUEST_TIMEOUT,
        health_probe_timeout: float = DEFAULT_HEALTH_PROBE_TIMEOUT,
        volume_map: dict[str, AdxVolumeMapping] | None = None,
        env_sources_dir: str | None = None,
        empty_dir_cwd: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._api_url = normalize_https_url("AGENT_RUNTIME_ADX_API_URL", api_url)
        self._ingress_url = normalize_https_url(
            "AGENT_RUNTIME_ADX_INGRESS_URL", ingress_url
        )
        ingress_parts = urlsplit(self._ingress_url)
        self._ingress_host = ingress_parts.hostname or ""
        if ingress_parts.path:
            raise ValueError("AGENT_RUNTIME_ADX_INGRESS_URL must be an HTTPS origin without a path")
        if not self._ingress_host:
            raise ValueError("AGENT_RUNTIME_ADX_INGRESS_URL must include a host")
        for label, key in (("AGENT_RUNTIME_ADX_API_KEY", api_key),
                           ("AGENT_RUNTIME_ADX_INGRESS_KEY", ingress_key)):
            if not isinstance(key, str) or not key.strip():
                raise ValueError(f"{label} must be a non-empty string")
        self._api_headers = {"X-Auth": api_key, "Accept": "application/json"}
        self._ingress_key = ingress_key
        self.namespace = validate_token("AGENT_RUNTIME_ADX_NAMESPACE", namespace)
        self.default_namespace = self.namespace
        self._name_prefix = validate_token(
            "AGENT_RUNTIME_ADX_NAME_PREFIX", name_prefix
        )
        self.request_timeout = positive_float(
            "AGENT_RUNTIME_ADX_REQUEST_TIMEOUT", request_timeout
        )
        self.health_probe_timeout = positive_float(
            "AGENT_RUNTIME_ADX_HEALTH_PROBE_TIMEOUT", health_probe_timeout
        )
        self._volume_map = dict(volume_map or {})
        self.env_sources_dir = validate_env_sources_dir(env_sources_dir)
        if empty_dir_cwd is not None:
            invalid_segment = any(part in ("", ".", "..") for part in empty_dir_cwd.split("/")[1:])
            if not empty_dir_cwd.startswith("/") or has_control(empty_dir_cwd) or invalid_segment:
                raise ValueError("AGENT_RUNTIME_ADX_EMPTY_DIR_CWD requires a canonical non-root path")
        self.empty_dir_cwd = empty_dir_cwd
        self._transport = transport
        # 结果不明的创建请求身份（供外层/运维对账；绝不暴露可删 ID 给上层入池）
        self._uncertain_creates: dict[str, dict[str, Any]] = {}

    @classmethod
    def from_env(cls, *, health_probe_timeout: float | None = None) -> "AdxPodClient":
        """从 AGENT_RUNTIME_ADX_* 环境变量装配；缺失/非法配置启动期 ValueError。"""
        def _required(name: str) -> str:
            raw = (os.getenv(name) or "").strip()
            if not raw:
                raise ValueError(f"{name} is required for adx deploy mode")
            return raw

        def setting(name: str, default=None):
            return os.getenv("AGENT_RUNTIME_ADX_" + name, "").strip() or default

        if health_probe_timeout is None:
            fallback = os.getenv("AGENT_RUNTIME_HEALTH_PROBE_TIMEOUT", "").strip()
            health_probe_timeout = setting("HEALTH_PROBE_TIMEOUT", fallback or DEFAULT_HEALTH_PROBE_TIMEOUT)
        return cls(
            api_url=_required("AGENT_RUNTIME_ADX_API_URL"),
            ingress_url=_required("AGENT_RUNTIME_ADX_INGRESS_URL"),
            api_key=_required("AGENT_RUNTIME_ADX_API_KEY"),
            ingress_key=_required("AGENT_RUNTIME_ADX_INGRESS_KEY"),
            namespace=setting("NAMESPACE", DEFAULT_NAMESPACE),
            name_prefix=setting("NAME_PREFIX", DEFAULT_NAME_PREFIX),
            request_timeout=setting("REQUEST_TIMEOUT", DEFAULT_REQUEST_TIMEOUT),
            health_probe_timeout=health_probe_timeout,
            volume_map=parse_volume_map(setting("VOLUME_MAP")),
            env_sources_dir=setting("ENV_SOURCES_DIR"),
            empty_dir_cwd=os.getenv("AGENT_RUNTIME_ADX_EMPTY_DIR_CWD") or None,
        )

    @property
    def uncertain_creates(self) -> dict[str, dict[str, Any]]:
        """结果不明的创建请求身份拷贝（按 request_id 索引，供对账/诊断）。"""
        return {key: dict(value) for key, value in self._uncertain_creates.items()}

    async def start(self) -> None:
        # 无后台连接池/守护任务；配置在构造期已完成校验。
        return None

    async def close(self) -> None:
        return None

    def _http_client(self, timeout: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=httpx.Timeout(float(timeout)),
            verify=True,
            trust_env=False,
            follow_redirects=False,
            transport=self._transport,
        )

    def _api_url_for(self, path: str) -> str:
        return f"{self._api_url}{API_BASE_PATH}{path}"

    def _ingress_url_for(self, env_id: str, port: int, path: str) -> str:
        suffix = path if path.startswith("/") else f"/{path}"
        return f"{self._ingress_url}/{quote(env_id, safe='')}/{int(port)}{suffix}"

    async def _ingress_get(
        self, env_id: str, port: int, path: str, *, timeout: float
    ) -> httpx.Response:
        url = self._ingress_url_for(env_id, port, path)
        headers = {"X-Auth": self._ingress_key, "Accept": "*/*"}
        async with self._http_client(timeout) as client:
            return await client.get(url, headers=headers)

    def _record_uncertain(
        self,
        *,
        name: str,
        request_id: str,
        expected_environment_id: str,
        reason: str,
        returned_environment_id: str = "",
    ) -> None:
        record = {
            "name": name,
            "namespace": self.namespace,
            "request_id": request_id,
            "expected_environment_id": expected_environment_id,
            "returned_environment_id": returned_environment_id,
            "reason": reason[:300],
            "recorded_at": time.time(),
        }
        self._uncertain_creates[request_id] = record
        while len(self._uncertain_creates) > _UNCERTAIN_CREATES_MAX:
            oldest = next(iter(self._uncertain_creates))
            self._uncertain_creates.pop(oldest, None)
        logger.warning(
            "adx create result uncertain (recorded for reconciliation): "
            "name=%s namespace=%s request_id=%s expected_env=%s returned_env=%s reason=%s",
            name,
            self.namespace,
            request_id,
            expected_environment_id,
            returned_environment_id or "-",
            reason[:300],
        )

    async def deploy(self, pod_spec: dict[str, Any]) -> PodDeployInfo:
        plan = translate_pod_spec(pod_spec)
        # cwd creates directories but does not hide existing image contents.
        if plan.ephemeral_cwd and plan.ephemeral_cwd != self.empty_dir_cwd:
            raise DeployFailed("adx emptyDir requires matching AGENT_RUNTIME_ADX_EMPTY_DIR_CWD")
        # 挂载映射缺失在任何网络调用前拒绝（不创建任何远端资源）
        for pvc in plan.pvc_mounts:
            if pvc.claim_name not in self._volume_map:
                raise DeployFailed(
                    f"adx deploy: pvc_mounts claim {pvc.claim_name!r} has no "
                    "AGENT_RUNTIME_ADX_VOLUME_MAP entry; refusing to guess a directory"
                )
        # env_from 从可信本地目录解析（值不落模板/日志）；显式 env 覆盖 envFrom
        env_values = resolve_deploy_env(self.env_sources_dir, plan)
        if AGENT_RPC_BEARER_ENV in env_values:
            raise DeployFailed(
                "adx deploy: env var JIUWENSWARM_AGENT_RPC_TOKEN (Gateway bearer "
                "token) must not be passed to AgentServer; AgentServer accepts only "
                "the SHA-256 verifier digest"
            )

        started = time.monotonic()
        reserve = min(REGISTER_RESERVE_SECONDS, plan.ready_timeout * 0.2)
        budget = plan.ready_timeout - reserve
        deadline = started + budget

        try:
            async with asyncio.timeout(budget):
                mounts = await self._ensure_volumes(plan.pvc_mounts, deadline)
        except TimeoutError as exc:
            raise DeployFailed("adx deploy: volume ensure exceeded deployment budget") from exc

        name = f"{self._name_prefix}-{uuid.uuid4().hex[:12]}"
        request_id = f"create-{uuid.uuid4()}"
        expected_id = f"{self.namespace}-{name}"
        remaining = deadline - time.monotonic()
        if remaining <= _CREATE_MIN_ATTEMPTS_BUDGET:
            raise DeployFailed(
                f"adx deploy: no time budget left after volume ensure: name={name} "
                f"request_id={request_id} budget={budget:.1f}s"
            )
        body = self._build_environment_body(plan, name, mounts, env_values, int(remaining))
        logger.info(
            "adx create environment: name=%s namespace=%s request_id=%s budget_s=%.1f",
            name, self.namespace, request_id, budget,
        )
        result = await self._create_with_retry(
            name=name,
            expected_id=expected_id,
            request_id=request_id,
            body=body,
            deadline=deadline,
        )
        env_id = result["environmentId"]
        pod_sse_url = self._ingress_url_for(env_id, plan.sse_port, plan.sse_path)
        # 归属已确认：此后失败/取消才允许把补偿 ID 交给上层兜底删除
        try:
            await self._wait_ingress_ready(env_id, plan, deadline)
        except BaseException as exc:  # noqa: BLE001 - 含取消路径
            _attach_owner(exc, env_id, self.namespace)
            raise
        logger.info(
            "adx environment ready: env=%s name=%s request_id=%s url=%s elapsed_s=%.1f",
            env_id,
            name,
            request_id,
            pod_sse_url,
            time.monotonic() - started,
        )
        return PodDeployInfo(
            pod_id=env_id,
            namespace=self.namespace,
            pod_ip=self._ingress_host,
            published_port=plan.sse_port,
            pod_sse_url=pod_sse_url,
            newly_created=True,
            health_path=plan.health_path,
        )

    def _build_environment_body(
        self,
        plan: DeployPlan,
        name: str,
        mounts: list[dict[str, Any]],
        env: dict[str, str],
        remaining: int,
    ) -> dict[str, Any]:
        # ADX 需要预留 30s 调度及 30s 启动余量。短预算用最小合法请求，仍受客户端截止时间限制。
        if remaining >= 65:
            create = remaining - 2
            schedule, init = 30, create - 60
        else:
            create, schedule, init = 31, 0, 0
        body: dict[str, Any] = {
            "name": name,
            "namespace": self.namespace,
            "image": plan.image,
            "ports": list(plan.ports),
            "createTimeoutSeconds": create,
            "scheduleTimeoutSeconds": schedule,
            "initCallTimeoutSeconds": init,
            "readinessProbe": dict(plan.readiness_probe),
        }
        if env:
            body["env"] = dict(env)
        if plan.ephemeral_cwd:
            # emptyDir 映射：Execd 在 runtime Ready 前创建目录及缺失父目录
            body["cwd"] = plan.ephemeral_cwd
        if plan.labels:
            body["labels"] = dict(plan.labels)
        if plan.resources:
            body.update(plan.resources)
        if plan.process is not None:
            body["process"] = plan.process
        elif plan.inherit_entrypoint:
            body["inheritEntrypoint"] = True
        if mounts:
            body["mounts"] = mounts
        return body

    async def _create_with_retry(
        self,
        *,
        name: str,
        expected_id: str,
        request_id: str,
        body: dict[str, Any],
        deadline: float,
    ) -> dict[str, Any]:
        url = self._api_url_for("/environments")
        headers = {**self._api_headers, "X-Request-Id": request_id}
        attempts = 0
        last_error = ""
        while attempts < 2:
            remaining = deadline - time.monotonic()
            if remaining <= _CREATE_MIN_ATTEMPTS_BUDGET:
                break
            attempts += 1
            try:
                async with self._http_client(remaining) as client:
                    resp = await client.post(url, headers=headers, json=body)
            except httpx.HTTPError as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                logger.warning(
                    "adx create transport error: name=%s request_id=%s attempt=%d error=%s",
                    name, request_id, attempts, last_error,
                )
                continue
            except asyncio.CancelledError:
                self._record_uncertain(
                    name=name,
                    request_id=request_id,
                    expected_environment_id=expected_id,
                    reason="cancelled while create request in flight",
                )
                raise
            if resp.status_code >= 400:
                detail = _parse_error_detail(resp)
                last_error = _format_error(detail)
                logger.warning(
                    "adx create error response: name=%s request_id=%s attempt=%d %s",
                    name, request_id, attempts, last_error,
                )
                if self._create_error_retryable(detail):
                    continue
                raise DeployFailed(
                    f"adx create environment failed: name={name} "
                    f"request_id={request_id} {last_error}"
                )
            try:
                result = _decode_envelope(resp, what="create environment")
            except DeployFailed as exc:
                last_error = str(exc)
                logger.warning(
                    "adx create malformed success response: name=%s request_id=%s attempt=%d error=%s",
                    name, request_id, attempts, last_error,
                )
                continue
            problem = self._check_create_result(
                result, expected_id=expected_id, request_id=request_id
            )
            if problem:
                returned_id = (
                    str(result.get("environmentId") or "")
                    if isinstance(result, dict)
                    else ""
                )
                self._record_uncertain(
                    name=name,
                    request_id=request_id,
                    expected_environment_id=expected_id,
                    returned_environment_id=returned_id,
                    reason=problem,
                )
                raise DeployFailed(
                    f"adx create environment not owned by this deploy: name={name} "
                    f"request_id={request_id} {problem}"
                )
            return result

        reason = last_error or "create result unknown"
        self._record_uncertain(
            name=name,
            request_id=request_id,
            expected_environment_id=expected_id,
            reason=reason,
        )
        raise DeployFailed(
            f"adx create environment outcome unknown (recorded for reconciliation): "
            f"name={name} request_id={request_id} attempts={attempts} detail={reason}"
        )

    @staticmethod
    def _create_error_retryable(detail: dict[str, Any]) -> bool:
        """按 ADX 错误契约判断创建失败是否可用相同身份重试一次。

        - ``retry=never`` 或 ``outcome=terminal``：明确终态/未开始，不重试。
        - 结构化错误带 ``same_operation``/``after_backoff`` 或 ``outcome=unknown``：
          允许用原请求身份与相同请求体重放。
        - 缺少结构化错误（如代理返回的 5xx/408/429）：保守按结果不明重放一次；
          4xx 客户端/配置错误直接失败。
        """
        retry_ = str(detail.get("retry") or "")
        outcome = str(detail.get("outcome") or "")
        if retry_ == "never" or outcome == "terminal":
            return False
        if retry_ in ("same_operation", "after_backoff") or outcome == "unknown":
            return True
        status = int(detail.get("status") or 0)
        return status in (408, 429) or not 400 <= status < 500

    @staticmethod
    def _check_create_result(
        result: Any, *, expected_id: str, request_id: str
    ) -> str:
        """归属校验：全部满足才返回空串；否则返回拒绝原因（不暴露可删 ID）。"""
        if not isinstance(result, dict):
            return "create result is not a JSON object"
        newly_created = result.get("newlyCreated")
        if newly_created is not True:
            return (
                "newlyCreated is not boolean true "
                f"({newly_created!r}); refusing to adopt a reused or unknown-ownership environment"
            )
        env_id = result.get("environmentId")
        if not isinstance(env_id, str) or env_id != expected_id:
            return (
                f"environmentId mismatch: expected {expected_id!r}, got {env_id!r}"
            )
        returned_request = result.get("requestId")
        if not isinstance(returned_request, str) or returned_request != request_id:
            return (
                f"creation requestId mismatch: expected {request_id!r}, "
                f"got {returned_request!r}"
            )
        status = result.get("status")
        if status != "running":
            return f"create result status is not running ({status!r})"
        return ""

    async def _ensure_volumes(
        self, pvc_mounts: tuple[PvcMount, ...], deadline: float,
    ) -> list[dict[str, Any]]:
        """确保被引用目录卷定义存在且一致，返回带卷 UID 的挂载引用列表。"""
        ensured: dict[str, str] = {}
        mounts: list[dict[str, Any]] = []
        for pvc in pvc_mounts:
            mapping = self._volume_map[pvc.claim_name]
            uid = ensured.get(mapping.volume_id)
            if uid is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                uid = await self._ensure_volume(mapping, min(self.request_timeout, remaining))
                ensured[mapping.volume_id] = uid
            mounts.append({
                "type": "bind",
                "target": pvc.mount_path,
                "options": ["ro"] if pvc.read_only else ["rw"],
                "volume_id": mapping.volume_id,
                "volume_uid": uid,
            })
        return mounts

    async def _ensure_volume(self, mapping: AdxVolumeMapping, timeout: float) -> str:
        url = self._api_url_for("/volumes")
        try:
            async with self._http_client(timeout) as client:
                resp = await client.post(url, headers=self._api_headers, json=mapping.ensure_body())
        except httpx.HTTPError as exc:
            raise DeployFailed(
                f"adx ensure volume failed: volume_id={mapping.volume_id} "
                f"error={type(exc).__name__}: {exc}"
            ) from exc
        if resp.status_code >= 400:
            detail = _parse_error_detail(resp)
            raise DeployFailed(
                f"adx ensure volume failed: volume_id={mapping.volume_id} "
                f"{_format_error(detail)}"
            )
        try:
            info = _decode_envelope(resp, what="ensure volume")
        except DeployFailed as exc:
            raise DeployFailed(
                f"adx ensure volume failed: volume_id={mapping.volume_id} {exc}"
            ) from exc
        if not isinstance(info, dict):
            raise DeployFailed(
                f"adx ensure volume: malformed response for volume_id={mapping.volume_id}"
            )
        uid = info.get("uid")
        if not valid_identifier(uid):
            raise DeployFailed(
                f"adx ensure volume: invalid uid for volume_id={mapping.volume_id}"
            )
        conflict = volume_spec_conflict(mapping, info.get("spec"))
        if conflict:
            raise DeployFailed(
                f"adx ensure volume conflict: volume_id={mapping.volume_id} {conflict}"
            )
        return uid

    @staticmethod
    def _healthy(response: httpx.Response) -> bool:
        if response.status_code >= 400:
            return False
        try:
            payload = response.json()
        except ValueError:
            return False
        return isinstance(payload, dict) and bool(payload.get("ok"))

    async def _wait_ingress_ready(
        self, env_id: str, plan: DeployPlan, deadline: float
    ) -> None:
        """创建成功后经可信入口确认应用健康（与创建/重试共享 ready_timeout 预算）。"""
        last = "no attempt"
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise DeployFailed(
                    f"adx environment not reachable through ingress within deploy "
                    f"budget: env={env_id} port={plan.sse_port} "
                    f"path={plan.health_path} last={last}"
                )
            timeout = min(self.health_probe_timeout, remaining)
            try:
                resp = await self._ingress_get(
                    env_id, plan.sse_port, plan.health_path, timeout=timeout
                )
                last = f"http {resp.status_code}"
                if self._healthy(resp):
                    return
            except httpx.HTTPError as exc:
                last = f"{type(exc).__name__}: {exc}"
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                continue
            await asyncio.sleep(min(plan.poll_interval, remaining))

    async def delete(self, pod_id: str, namespace: str) -> str:
        """Only acknowledge confirmed deletion or absence. Never delete volumes."""
        if not isinstance(pod_id, str) or not pod_id:
            raise DeployFailed("adx delete: missing environment ID")
        if namespace and namespace != self.namespace:
            raise DeployFailed("adx delete: namespace mismatch")
        url = self._api_url_for(f"/environments/{quote(pod_id, safe='')}")
        request_id = f"delete-{uuid.uuid4()}"
        headers = {**self._api_headers, "X-Request-Id": request_id}
        try:
            async with self._http_client(self.request_timeout) as client:
                resp = await client.delete(url, headers=headers)
        except httpx.HTTPError as exc:
            raise DeployFailed(
                f"adx delete environment failed: env={pod_id} "
                f"request_id={request_id} error={type(exc).__name__}: {exc}"
            ) from exc
        if resp.status_code != 200:
            detail = _parse_error_detail(resp)
            if _confirmed_not_found(detail) and detail["environmentId"] == pod_id:
                return pod_id
            raise DeployFailed(
                f"adx delete environment failed: env={pod_id} "
                f"request_id={request_id} {_format_error(detail)}"
            )
        try:
            payload = resp.json()
        except ValueError:
            payload = None
        # DELETE without termination options returns a 200 envelope with null data.
        result = payload if isinstance(payload, dict) else {}
        code = result.get("code")
        valid_code = type(code) is int and code == 200
        if not valid_code or result.get("data", False) is not None or "error" in result:
            raise DeployFailed(
                f"adx delete environment failed: env={pod_id} request_id={request_id} "
                f"envelope_code={code if type(code) is int else 'invalid'}"
            )
        logger.info("adx delete environment ok: env=%s request_id=%s", pod_id, request_id)
        return pod_id

    async def _get_instance_view(self, pod_id: str) -> dict[str, Any] | None:
        """精确查询单个 Environment 视图。

        仅结构化确认的 404 NOT_FOUND 返回 ``None``；其余异常/未确认 404/畸形响应
        全部抛 DeployFailed，避免上层把控制面故障当成实例消失而误 purge。
        """
        url = f"{self._api_url}/api/instances"
        params = {"instance_id": pod_id}
        try:
            async with self._http_client(self.request_timeout) as client:
                resp = await client.get(url, headers=self._api_headers, params=params)
        except httpx.HTTPError as exc:
            raise DeployFailed(
                f"adx get instance failed: env={pod_id} "
                f"error={type(exc).__name__}: {exc}"
            ) from exc
        if resp.status_code == 404:
            detail = _parse_error_detail(resp)
            if _confirmed_not_found(detail):
                return None
            raise DeployFailed(
                f"adx get instance unconfirmed 404: env={pod_id} {_format_error(detail)}"
            )
        if resp.status_code >= 400:
            detail = _parse_error_detail(resp)
            raise DeployFailed(
                f"adx get instance failed: env={pod_id} {_format_error(detail)}"
            )
        try:
            payload = resp.json()
        except ValueError as exc:
            raise DeployFailed(
                f"adx get instance: non-JSON response env={pod_id}"
            ) from exc
        if not isinstance(payload, list):
            raise DeployFailed(
                f"adx get instance: expected an array response env={pod_id}"
            )
        if not payload:
            raise DeployFailed(
                f"adx get instance: exact query returned an empty array env={pod_id}"
            )
        for item in payload:
            if isinstance(item, dict) and item.get("id") == pod_id:
                return item
        raise DeployFailed(
            f"adx get instance: exact query returned no matching instance env={pod_id}"
        )

    def _pod_info_from_view(self, pod_id: str, view: dict[str, Any]) -> PodInfo:
        status = view.get("status")
        if not isinstance(status, str) or not status:
            raise DeployFailed(
                f"adx get instance: view missing status env={pod_id}"
            )
        phase_map: dict[str, tuple[str, bool]] = {
            "running": ("Running", True),
            "pending": ("Pending", False),
            "starting": ("Pending", False),
            "resuming": ("Pending", False),
            "pausing": ("Pausing", False),
            "paused": ("Paused", False),
            "failed": ("Failed", False),
            "deleting": ("Terminating", False),
            "deleted": ("Terminating", False),
        }
        mapped = phase_map.get(status)
        if mapped is None:
            raise DeployFailed(
                f"adx get instance: unknown environment status env={pod_id} status={status!r}"
            )
        phase, ready = mapped
        reason = ""
        failure = view.get("failure")
        if isinstance(failure, dict):
            # PodInfo.reason 会进入巡检日志，只保留 ADX RuntimeFailureReason 枚举。
            reason = failure.get("reason")
            if reason not in (
                "OomKilled", "Exited", "RuntimeStopped", "Missing", "ProbeFailed",
                "DeadlineExceeded", "WorkspaceQuotaExceeded",
            ):
                reason = "Failure"
        elif status != "running":
            reason = status
        return PodInfo(
            pod_id=pod_id,
            namespace=self.namespace,
            phase=phase,
            ready=ready,
            pod_ip=self._ingress_host,
            labels=None,
            reason=reason,
        )

    async def get_pod(self, pod_id: str, namespace: str) -> PodInfo | None:
        if not isinstance(pod_id, str) or not pod_id:
            raise DeployFailed("adx get_pod: environment id is required")
        if namespace and namespace != self.namespace:
            logger.warning(
                "adx get_pod skipped (namespace mismatch): env=%s namespace=%s "
                "provider_namespace=%s",
                pod_id, namespace, self.namespace,
            )
            return None
        view = await self._get_instance_view(pod_id)
        if view is None:
            return None
        return self._pod_info_from_view(pod_id, view)

    async def list_pods(self, namespace: str, label_selector: str) -> list[PodInfo]:
        raise DeployFailed(
            "adx deploy mode does not support list_pods / bulk cleanup: ADX instance "
            "views do not expose labels, so environment ownership cannot be verified "
            "by label selector; rely on resource-pool reclaim/delete instead"
        )

    async def probe_health(
        self,
        pod_ip: str,
        sse_port: int,
        health_path: str = "/health",
        *,
        timeout: float = DEFAULT_HEALTH_PROBE_TIMEOUT,
    ) -> bool:
        raise DeployFailed(
            "adx deploy mode cannot probe health without environment identity; "
            "use probe_pod_health"
        )

    async def probe_pod_health(
        self,
        *,
        pod_id: str,
        namespace: str,
        pod_ip: str,
        sse_port: int,
        health_path: str = "/health",
        timeout: float | None = None,
    ) -> bool:
        """先确认运行状态，避免唤醒暂停实例。入口异常上抛，只有明确的应用失败才返回 False。"""
        effective_timeout = (
            self.health_probe_timeout if timeout is None else positive_float("timeout", timeout)
        )
        if namespace and namespace != self.namespace:
            raise DeployFailed(
                f"adx probe namespace mismatch: env={pod_id} namespace={namespace} "
                f"provider_namespace={self.namespace}"
            )
        pod = await self.get_pod(pod_id, namespace)
        if pod is None:
            raise DeployFailed(f"adx probe: environment confirmed absent: env={pod_id}")
        if not pod.ready:
            if pod.phase in ("Pending", "Paused", "Pausing"):
                return True
            raise DeployFailed(f"adx probe: environment not running: env={pod_id} phase={pod.phase}")
        health_path = adx_health_path(health_path)
        try:
            resp = await self._ingress_get(
                pod_id, sse_port, health_path, timeout=effective_timeout
            )
        except httpx.HTTPError as exc:
            raise DeployFailed(
                f"adx probe transport error: env={pod_id} "
                f"error={type(exc).__name__}: {exc}"
            ) from exc
        status_code = resp.status_code
        if self._healthy(resp):
            return True
        if status_code in INGRESS_ERROR_STATUSES:
            # 入口自身可生成的状态码或 404 歧义（入口 404 不证明应用返回）：保守重试
            raise DeployFailed(
                f"adx probe ambiguous ingress/entry response {status_code}: env={pod_id}"
            )
        logger.info(
            "adx probe app unhealthy: env=%s status=%s path=%s",
            pod_id, status_code, health_path,
        )
        return False

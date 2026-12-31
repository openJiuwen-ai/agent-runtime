# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""把 foundation 校验英文句归类为可本地化错误码（管理面展示用）。

foundation ``config_contract`` 仍保留英文 ``message``（日志 / Runtime 联调）；
Manager 在预检失败时优先抽出稳定 ``code`` + 参数，前端按 TemplateInUse 同套路 i18n。
连带噪音（容器因校验失败被丢弃后的 “not present”）会被压掉，只保留根因。
"""

from __future__ import annotations

import ast
import re
from typing import Any

from manager_server.core.template.errors import TemplateValidationError

# foundation 文案稳定子串（改 foundation 句子时须同步这里）。
_DUP_ENV = re.compile(
    r"\.name ['\"](?P<name>[^'\"]+)['\"] duplicates an earlier env entry"
)
_VOL_UNUSED = re.compile(
    r"volumes not mounted by any container:\s*(?P<names>.+?)\s*$"
)
_VOL_UNDEF = re.compile(
    r"\.name ['\"](?P<name>[^'\"]+)['\"] is not defined in the template volumes"
)
_CASCADE_MARKERS = (
    "not present in the containers section",
    "not referenced by any template",
)
_VALUE_ERROR_PREFIX = re.compile(r"^Value error,\s*", re.I)
_TZ_LOCAL = re.compile(
    r"periodic_refresh_timezone must be an IANA name or UTC "
    r"\(got (?P<value>.+?)\); 'local' is not allowed"
)
_TZ_UNRESOLVED = re.compile(
    r"periodic_refresh_timezone (?P<value>'[^']*'|\"[^\"]*\") cannot be resolved"
)
_TZ_NOT_STR = re.compile(r"periodic_refresh_timezone must be a string")
_PR_TIME_INVALID = re.compile(
    r"invalid periodic_refresh time (?P<value>.+?): expect HH:MM"
)
_PR_TIMES_REQUIRED = re.compile(
    r"periodic_refresh_enabled requires at least one HH:MM"
)
_EG_WINDOW = re.compile(
    r"^repeat_window_chars must be >= (?P<minimum>\d+)$"
)
_EG_REPEAT_MAX = re.compile(
    r"^repeat_max_pattern_chars must be >= repeat_min_pattern_chars$"
)
_EG_CRITICAL = re.compile(
    r"^critical_threshold must be >= warning_threshold$"
)
_EG_MISSING = re.compile(
    r"^(?P<field>[\w.]+) is missing fields: (?P<fields>.+)$"
)
_EG_UNKNOWN = re.compile(
    r"^(?P<field>[\w.]+) contains unknown fields: (?P<fields>.+)$"
)
_EG_NOT_OBJECT = re.compile(r"^(?P<field>[\w.]+) must be an object$")
_EG_BOOL = re.compile(r"^(?P<field>[\w.]+) must be a boolean$")
_EG_INT = re.compile(r"^(?P<field>[\w.]+) must be an integer$")
_EG_MIN = re.compile(r"^(?P<field>[\w.]+) must be >= (?P<minimum>-?\d+)$")
_EG_MAX = re.compile(r"^(?P<field>[\w.]+) must be <= (?P<maximum>-?\d+)$")
# 通用句式只认执行护栏字段，避免把其它模板校验误标成 execution_guard_*。
_EG_FIELDS = frozenset({
    "body",
    "model_anomaly_detection_rail",
    "tool_loop_compact",
    "circuit_breaker",
    "model_anomaly_detection_rail.enabled",
    "tool_loop_compact.enabled",
    "circuit_breaker.enabled",
    "max_retries",
    "transient_max_retries",
    "repeat_min_pattern_chars",
    "repeat_max_pattern_chars",
    "repeat_min_count",
    "repeat_min_total_chars",
    "repeat_window_chars",
    "single_char_repeat_count",
    "consecutive_threshold",
    "bailout_threshold",
    "warning_threshold",
    "critical_threshold",
    "global_breaker_threshold",
    "unknown_tool_threshold",
})


def _execution_guard_field(match: re.Match[str]) -> str | None:
    field = match.group("field")
    return field if field in _EG_FIELDS else None


def _parse_name_list(raw: str) -> list[str]:
    text = raw.strip()
    try:
        value = ast.literal_eval(text)
    except (SyntaxError, ValueError):
        value = None
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value if str(item).strip()]
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        if not inner:
            return []
        return [part.strip().strip("'\"") for part in inner.split(",") if part.strip()]
    return [text] if text else []


def _is_cascade(message: str) -> bool:
    text = message.strip()
    return any(marker in text for marker in _CASCADE_MARKERS)


def _strip_quotes(raw: str) -> str:
    text = (raw or "").strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {"'", '"'}:
        return text[1:-1]
    return text


def _message_candidates(message: str) -> list[str]:
    raw = (message or "").strip()
    if not raw:
        return []
    chunks = [raw, *raw.splitlines()]
    seen: set[str] = set()
    out: list[str] = []
    for chunk in chunks:
        text = _VALUE_ERROR_PREFIX.sub("", chunk.strip())
        lowered = text.lower()
        if lowered.startswith("invalid configuration:"):
            text = text.split(":", 1)[1].strip()
            text = _VALUE_ERROR_PREFIX.sub("", text)
        if text and text not in seen:
            seen.add(text)
            out.append(text)
    return out


def classify_message(message: str) -> TemplateValidationError | None:
    """单条英文校验句 → 结构化错误；无法识别则返回 None。

    ``message`` 使用中文操作建议：当前 Manager Web 对结构化 detail 会优先展示
    ``message`` 字段；前端也可再按 ``code`` 做 i18n。
    """
    for text in _message_candidates(message):
        classified = _classify_one(text)
        if classified is not None:
            return classified
    return None


def _classify_one(text: str) -> TemplateValidationError | None:
    match = _TZ_LOCAL.search(text)
    if match:
        value = _strip_quotes(match.group("value"))
        return TemplateValidationError(
            "periodic_refresh_timezone_local",
            "时区不能填写 local，请从列表中选择 IANA 时区或 UTC。",
            value=value,
            field="periodic_refresh_timezone",
        )
    match = _TZ_UNRESOLVED.search(text)
    if match:
        value = _strip_quotes(match.group("value"))
        return TemplateValidationError(
            "periodic_refresh_timezone_unresolved",
            f"时区「{value}」无法识别，请从列表中选择 IANA 时区或 UTC。",
            value=value,
            field="periodic_refresh_timezone",
        )
    if _TZ_NOT_STR.search(text):
        return TemplateValidationError(
            "periodic_refresh_timezone_type",
            "时区须为 IANA 时区名或 UTC。",
            field="periodic_refresh_timezone",
        )
    match = _PR_TIME_INVALID.search(text)
    if match:
        value = _strip_quotes(match.group("value"))
        return TemplateValidationError(
            "periodic_refresh_time_invalid",
            f"触发时刻格式无效：{value}（需要 HH:MM）",
            value=value,
            field="periodic_refresh_times",
        )
    if _PR_TIMES_REQUIRED.search(text):
        return TemplateValidationError(
            "periodic_refresh_times_required",
            "启用定期重建时至少配置一个触发时刻",
            field="periodic_refresh_times",
        )
    match = _EG_WINDOW.fullmatch(text)
    if match:
        minimum = int(match.group("minimum"))
        return TemplateValidationError(
            "execution_guard_window",
            f"检测窗口长度不能小于 {minimum}",
            field="repeat_window_chars",
            minimum=minimum,
        )
    if _EG_REPEAT_MAX.fullmatch(text):
        return TemplateValidationError(
            "execution_guard_repeat_max",
            "重复片段最长长度不能小于最短长度",
            field="repeat_max_pattern_chars",
        )
    if _EG_CRITICAL.fullmatch(text):
        return TemplateValidationError(
            "execution_guard_critical",
            "强制结束阈值不能小于告警阈值",
            field="critical_threshold",
        )
    match = _EG_MISSING.fullmatch(text)
    if match:
        field = _execution_guard_field(match)
        if field:
            return TemplateValidationError(
                "execution_guard_missing_fields",
                f"{field} 缺少字段：{match.group('fields')}",
                field=field,
                fields=match.group("fields"),
            )
    match = _EG_UNKNOWN.fullmatch(text)
    if match:
        field = _execution_guard_field(match)
        if field:
            return TemplateValidationError(
                "execution_guard_unknown_fields",
                f"{field} 含有未知字段：{match.group('fields')}",
                field=field,
                fields=match.group("fields"),
            )
    match = _EG_NOT_OBJECT.fullmatch(text)
    if match:
        field = _execution_guard_field(match)
        if field:
            return TemplateValidationError(
                "execution_guard_not_object",
                f"{field} 须为对象",
                field=field,
            )
    match = _EG_BOOL.fullmatch(text)
    if match:
        field = _execution_guard_field(match)
        if field:
            return TemplateValidationError(
                "execution_guard_not_boolean",
                f"{field} 须为开关值",
                field=field,
            )
    match = _EG_INT.fullmatch(text)
    if match:
        field = _execution_guard_field(match)
        if field:
            return TemplateValidationError(
                "execution_guard_not_integer",
                f"{field} 须为整数",
                field=field,
            )
    match = _EG_MAX.fullmatch(text)
    if match:
        field = _execution_guard_field(match)
        if field:
            maximum = int(match.group("maximum"))
            return TemplateValidationError(
                "execution_guard_above_maximum",
                f"{field} 不能大于 {maximum}",
                field=field,
                maximum=maximum,
            )
    match = _EG_MIN.fullmatch(text)
    if match:
        field = _execution_guard_field(match)
        if field:
            minimum = int(match.group("minimum"))
            return TemplateValidationError(
                "execution_guard_below_minimum",
                f"{field} 不能小于 {minimum}",
                field=field,
                minimum=minimum,
            )
    match = _DUP_ENV.search(text)
    if match:
        name = match.group("name")
        return TemplateValidationError(
            "duplicate_env_name",
            f"环境变量「{name}」重复了，请只保留一项后再保存。",
            name=name,
        )
    match = _VOL_UNUSED.search(text)
    if match:
        names = _parse_name_list(match.group("names"))
        joined = ", ".join(names) if names else ""
        return TemplateValidationError(
            "volumes_not_mounted",
            (
                f"卷「{joined}」已声明但未被任何容器挂载。"
                "请在主容器或 Sandbox 的 volumeMounts 中按名称引用，或从 volumes 中删除。"
            ),
            names=names,
            name=joined,
        )
    match = _VOL_UNDEF.search(text)
    if match:
        name = match.group("name")
        return TemplateValidationError(
            "volume_mount_undefined",
            (
                f"挂载名「{name}」未在运行时模板的 volumes 中定义。"
                "请先在 volumes 中声明同名卷，或删掉该 volumeMount。"
            ),
            name=name,
        )
    return None


def raise_from_validation_errors(
    errors: list[dict[str, str]],
    *,
    template_id: str = "",
) -> None:
    """有错误则抛出；优先可本地化根因。

    有根因时，连锁 not-present / not-referenced 不进入抛出文案（避免噪音）。
    若只有这类级联句（例如全量投影里孤立未引用容器），则保留原文，避免信息回退。
    """
    if not errors:
        return
    primary: list[TemplateValidationError] = []
    leftovers: list[str] = []
    for item in errors:
        path = str(item.get("path") or "").strip()
        message = str(item.get("message") or "").strip()
        blob = f"{path}: {message}" if path else message
        if _is_cascade(message):
            if blob:
                leftovers.append(blob)
            continue
        classified = classify_message(message)
        if classified is not None:
            primary.append(classified)
        elif blob:
            leftovers.append(blob)
    if primary:
        raise primary[0]
    tid = str(template_id or "").strip()
    detail = "; ".join(leftovers) if leftovers else "no detail reported by foundation"
    prefix = f"runtime config validation failed template_id={tid}: " if tid else (
        "runtime config validation failed: "
    )
    raise ValueError(prefix + detail)


def maybe_classify_value_error(exc: ValueError) -> ValueError:
    """Runtime 透传英文句 / 旧预检长句 → 尽量升成 TemplateValidationError。"""
    if isinstance(exc, TemplateValidationError):
        return exc
    classified = classify_message(str(exc))
    return classified if classified is not None else exc


def validation_http_detail(exc: TemplateValidationError) -> dict[str, Any]:
    """FastAPI ``detail`` 对象，供前端按 code 本地化。"""
    detail: dict[str, Any] = {
        "code": exc.code,
        "message": str(exc),
    }
    detail.update(exc.fields)
    return detail

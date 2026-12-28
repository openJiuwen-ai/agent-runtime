"""React 模板压缩器模型字段剥离：压缩器模型不再可配，统一继承主 agent 模型。

压缩器（dialogue / current_round / round_level）继承 ``PrefixCompactProcessorConfig``，
其 ``model``（ModelRequestConfig）与 ``model_client``（ModelClientConfig）内联子对象
缺省时，运行时 ``ContextProcessorRail`` 会回填主 agent 模型（见 agent-core
``context_processor_rail.py`` 的 ``_merge_processors``）。

历史上压缩器支持通过 ``model_template_id`` 指定独立摘要模型，但该链路存在
解析不对称与配置缓存不一致问题（issue #9059），现已整体下线：保存与推送
路径统一剥离 ``model`` / ``model_client`` / ``model_template_id``，历史数据
中残留的字段在推送时一并清除。

存量数据中可能残留 ``model_template_id``（升级前配置过压缩器模型的 react
模板）：这类残留**不计入** model_template 的被引用数、不拦截删除/禁用——
字段已无任何运行时语义，且界面上既不可见也不可编辑，若参与拦截会形成
无显式出口的阻塞（检视意见，2026-12-28）。残留字段在模板下次推送时被
剥离，无需人工清理。
"""

from __future__ import annotations

import copy
import logging
from typing import Any

logger = logging.getLogger(__name__)

# 调用模型的三个压缩器子配置键（其余子配置不调用模型）。
COMPRESSOR_CONFIG_KEYS: tuple[str, ...] = (
    "dialogue_compressor_config",
    "current_round_compressor_config",
    "round_level_compressor_config",
)

# 压缩器子配置中随本方案下线的模型相关键。
_COMPRESSOR_MODEL_KEYS: tuple[str, ...] = ("model", "model_client", "model_template_id")


def strip_react_body_compressor_models(body: dict[str, Any]) -> dict[str, Any]:
    """剥离 body 中三个压缩器子配置的模型字段，返回剥离后的深拷贝。

    移除 ``model`` / ``model_client`` / ``model_template_id``，其余键原样保留；
    ``context_engine_config`` 缺失或不含压缩器子配置时原样返回。检测到被剥离
    字段时打 warning（覆盖历史存量数据与旧版前端/直连 API 提交两种来源）。
    """
    resolved = copy.deepcopy(body)
    context_engine = resolved.get("context_engine_config")
    if not isinstance(context_engine, dict):
        return resolved
    stripped: list[str] = []
    for key in COMPRESSOR_CONFIG_KEYS:
        cfg = context_engine.get(key)
        if not isinstance(cfg, dict):
            continue
        removed = [name for name in _COMPRESSOR_MODEL_KEYS if name in cfg]
        for name in removed:
            cfg.pop(name, None)
        if removed:
            stripped.append(f"{key}:{'+'.join(removed)}")
    if stripped:
        logger.warning(
            "[compressor_model] stripped compressor model config (not configurable, "
            "compressors inherit the main agent model): %s",
            ", ".join(stripped),
        )
    return resolved

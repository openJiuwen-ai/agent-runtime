"""Translate DSH ACP updates without assuming chunk means token streaming."""
from __future__ import annotations

from typing import Any, Mapping

from ...contract.events import ItemEvent, ItemPhase, OutputChannel
from ...kit.accumulator import TurnAccumulator


def apply_update(update: Mapping[str, Any], acc: TurnAccumulator) -> list[Any]:
    kind = update.get('sessionUpdate')
    if kind == 'multi_harness/tool_input_progress':
        name = str(update.get('name') or 'tool')
        try:
            size = int(update.get('bytes') or 0)
        except (TypeError, ValueError):
            size = 0
        label = (f'工具参数已生成，等待执行：{name}（{size} 字节）'
                 if update.get('complete') else
                 f'正在生成工具参数：{name}（已接收 {size} 字节）')
        item_id = str(update.get('itemId') or '')
        if not item_id:
            return []
        return [ItemEvent(item_id=item_id,
                          item_type='provider:dsh-tool-input', phase=ItemPhase.UPDATED,
                          data={'name': label})]
    if kind in ('agent_message_chunk', 'agent_thought_chunk'):
        content = update.get('content') or {}
        if content.get('type') != 'text':
            return []
        text = content.get('text')
        if not isinstance(text, str) or not text:
            return []
        channel = (OutputChannel.REASONING if kind == 'agent_thought_chunk'
                   else OutputChannel.ANSWER)
        key = f"{channel.value}:{update.get('messageId') or 'default'}"
        event = acc.text_delta(key=key, text=text, channel=channel)
        return [event] if event is not None else []
    if kind == 'tool_call':
        call_id = str(update.get('toolCallId') or '')
        if not call_id:
            return []
        args = update.get('rawInput')
        return [acc.tool_started(call_id=call_id,
            name=str(update.get('title') or update.get('kind') or 'tool'),
            arguments=args if isinstance(args, Mapping) else {})]
    if kind == 'tool_call_update' and update.get('status') in ('completed', 'failed'):
        call_id = str(update.get('toolCallId') or '')
        if not call_id:
            return []
        event = acc.tool_completed(call_id=call_id, result=update.get('content'),
                                   is_error=update.get('status') == 'failed')
        return [event] if event is not None else []
    # ACP usage_update is context occupancy, not billing token usage.
    if kind == 'usage_update':
        acc.note(acp_context_usage=dict(update))
    return []

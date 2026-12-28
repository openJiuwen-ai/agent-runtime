"""Reconcile live provider chunks with ACP's later committed text blocks."""
from __future__ import annotations

import time
from typing import Any


class LiveTextProjection:
    def __init__(self) -> None:
        self.pending = {'agent_thought_chunk': '', 'agent_message_chunk': ''}
        self.revisions: dict[str, int] = {}
        self.tool_inputs: dict[tuple[str, int], dict[str, Any]] = {}

    def live(self, frame: dict[str, Any]) -> dict[str, Any] | None:
        attempt = frame.get('attemptId')
        revision = frame.get('revision')
        if not isinstance(attempt, str) or not isinstance(revision, int):
            raise ValueError('DSH live frame has no attempt identity')
        if revision <= self.revisions.get(attempt, -1):
            return None
        self.revisions[attempt] = revision
        if frame.get('type') == 'end':
            self.tool_inputs = {key: value for key, value in self.tool_inputs.items()
                                if key[0] != attempt}
            outcome = frame.get('outcome') or {}
            if (any(self.pending.values()) and
                    (outcome.get('kind') != 'committed' or
                     outcome.get('eventType') != 'assistant/message')):
                raise ValueError('DSH streamed attempt did not commit a message')
            return None
        chunk = frame.get('chunk') or {}
        if frame.get('type') == 'chunk':
            progress = self._tool_progress(attempt, chunk)
            if progress is not None:
                return progress
        kind = {'reasoning-delta': 'agent_thought_chunk',
                'text-delta': 'agent_message_chunk'}.get(chunk.get('type'))
        text = chunk.get('text')
        if frame.get('type') != 'chunk' or kind is None or not isinstance(text, str) or not text:
            return None
        self.pending[kind] += text
        return {'sessionUpdate': kind, 'content': {'type': 'text', 'text': text}}

    def _tool_progress(self, attempt: str, chunk: dict[str, Any]) -> dict[str, Any] | None:
        index = chunk.get('index')
        if not isinstance(index, int):
            return None
        key = (attempt, index)
        if chunk.get('type') == 'block-end':
            state = self.tool_inputs.pop(key, None)
            if state is None:
                return None
            return {'sessionUpdate': 'multi_harness/tool_input_progress',
                    'itemId': f'{attempt}:{index}', 'name': state['name'],
                    'bytes': state['bytes'], 'complete': True}
        if chunk.get('type') != 'tool-call-delta':
            return None
        first = key not in self.tool_inputs
        state = self.tool_inputs.setdefault(key, {'name': 'tool', 'bytes': 0, 'last': 0.0})
        if isinstance(chunk.get('name'), str) and chunk['name']:
            state['name'] = chunk['name'][:80]
        delta = chunk.get('argumentsDelta')
        if isinstance(delta, str):
            state['bytes'] += len(delta.encode('utf-8'))
        now = time.monotonic()
        if not first and now - state['last'] < 1.0:
            return None
        state['last'] = now
        return {'sessionUpdate': 'multi_harness/tool_input_progress',
                'itemId': f'{attempt}:{index}', 'name': state['name'],
                'bytes': state['bytes'], 'complete': False}

    def committed(self, update: dict[str, Any]) -> dict[str, Any] | None:
        kind = update.get('sessionUpdate')
        if kind not in self.pending:
            return update
        content = update.get('content') or {}
        text = content.get('text')
        pending = self.pending[kind]
        if content.get('type') != 'text' or not isinstance(text, str) or not pending:
            return update
        if pending.startswith(text):
            self.pending[kind] = pending[len(text):]
            return None
        if text.startswith(pending):
            self.pending[kind] = ''
            return {**update, 'content': {**content, 'text': text[len(pending):]}}
        # Never silently append a conflicting committed answer after live output.
        raise ValueError('DSH committed text differs from live stream')

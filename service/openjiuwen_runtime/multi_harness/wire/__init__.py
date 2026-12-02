"""对外事件词表。框架内部事件是中立的，这一层负责翻成外部认的名字。"""

from __future__ import annotations

from .chat_events import PUSH_READY, ChatFrame, error_frame, final_frame, project_event

__all__ = ["ChatFrame", "project_event", "final_frame", "error_frame", "PUSH_READY"]

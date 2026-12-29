"""编辑工作副本：集群工作台通过请求头把读写切到当前用户草稿。"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException, Request

DRAFT_HEADER = "X-Manager-Config-Draft"


def wants_config_draft(request: Request | None) -> bool:
    if request is None:
        return False
    raw = str(
        request.headers.get(DRAFT_HEADER)
        or request.headers.get(DRAFT_HEADER.lower())
        or ""
    ).strip().lower()
    return raw in {"1", "true", "yes", "draft"}


def require_user_id(user: Any) -> str:
    user_id = str(getattr(user, "user_id", "") or "").strip()
    if not user_id:
        raise HTTPException(status_code=401, detail="unauthorized")
    return user_id

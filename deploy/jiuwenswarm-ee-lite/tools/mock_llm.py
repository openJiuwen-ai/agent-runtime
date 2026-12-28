# coding: utf-8
"""Mock LLM:OpenAI 兼容 /v1/chat/completions 假端点(shell 版,常驻进程)。

从 ee-lite e2e tests/helpers/mock_llm.py 移植为独立服务:固定端口(缺省
65501)供 seed_instance.py 的模型模板 api_base 指向,流式/非流式都支持,
用于验证 pod → LLM 全链穿透。

回复选择(两级):
1. 映射表优先:config/mock_llm_replies.json 里按序匹配【最后一条 user 消息
   文本】(子串包含;以 "re:" 开头为正则),首个命中的固定回复生效——
   用例作者加"触发串→回复"只需编辑该文件(每次请求热读,改完即生效);
2. 都不命中 → 默认台词 f"你好,我是{model}助手"(model 取请求体,
   便于从回复内容确认 pod 解析到了哪个模型模板)。

请求字段断言:规则可携带 asserts 数组,对命中的请求做字段正则匹配并
记录结果(如:工作空间路径出现在系统提示词里)。端点:
  GET  /assertions       断言结果列表(seq/ts/match/asserts[ok+captured])
  POST /assertions/reset 清空断言记录(用例开始前重置)
  GET  /requests/last    最近一次请求的完整 body(调 regex 用)

启动:python tools/mock_llm.py
  (PORT_MOCK_LLM 覆盖端口;PORT_MOCK_HOST 覆盖监听地址,容器内为 0.0.0.0)
"""

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, AsyncIterator

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

# 请求→固定回复映射表(config/mock_llm_replies.json;每次请求热读,改完即生效)
_REPLIES_FILE = os.environ.get(
    "MOCK_LLM_REPLIES",
    str(Path(__file__).resolve().parents[1] / "config" / "mock_llm_replies.json"))


def _load_replies() -> tuple[list[dict], str]:
    try:
        with open(_REPLIES_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
        return (data.get("rules") or []), str(data.get("default") or "")
    except Exception:
        return [], ""


def _msg_text(content: Any) -> str:
    if isinstance(content, list):
        content = " ".join(
            str(part.get("text") or "") for part in content
            if isinstance(part, dict))
    return str(content or "")


def _last_user_text(messages: list[dict]) -> str:
    for msg in reversed(messages or []):
        if msg.get("role") == "user":
            return _msg_text(msg.get("content"))
    return ""


def _request_fields(body: dict) -> dict[str, str]:
    """断言可选择的请求字段:system / last_user / all_text。"""
    messages = (body or {}).get("messages") or []
    system_parts: list[str] = []
    all_parts: list[str] = []
    for msg in messages:
        text = _msg_text(msg.get("content"))
        all_parts.append(text)
        if msg.get("role") == "system":
            system_parts.append(text)
    return {
        "system": "\n".join(system_parts),
        "last_user": _last_user_text(messages),
        "all_text": "\n".join(all_parts),
    }


def _rule_matches(rule: dict, user_text: str, fields: dict[str, str] | None = None) -> bool:
    """match 默认对 last_user;规则可带 match_field 换评估字段
    (system/last_user/all_text)——如触发串只出现在历史消息里时用 all_text。"""
    expr = str(rule.get("match") or "")
    if not expr:
        return False
    field = str(rule.get("match_field") or "last_user")
    text = (fields or {}).get(field, user_text) or user_text
    if expr.startswith("re:"):
        return bool(re.search(expr[3:], text))
    return expr in text


def _eval_rule_asserts(rule: dict, fields: dict[str, str]) -> list[dict]:
    """评估一条规则的 asserts:[{name, field, regex, group}] → 结果记录。"""
    out: list[dict] = []
    for a in (rule.get("asserts") or []):
        if not isinstance(a, dict):
            continue
        name = str(a.get("name") or "")[:64]
        pattern = str(a.get("regex") or "")
        field = str(a.get("field") or "all_text")
        try:
            group = int(a.get("group") or 0)
        except (TypeError, ValueError):
            group = 0
        text = fields.get(field) or fields["all_text"]
        ok, captured = False, ""
        try:
            m = re.search(pattern, text)
            if m:
                ok = True
                captured = (m.group(group) if m.groups() else m.group(0)) or ""
        except re.error as exc:
            captured = f"(regex error: {exc})"
        out.append({"name": name, "field": field, "regex": pattern,
                    "ok": ok, "captured": captured})
    return out


app = FastAPI()
_req_no = 0
_LAST_REQUEST: dict[str, Any] | None = None
_ASSERTS: list[dict] = []
_ASSERTS_LOCK = threading.Lock()
_REQ_HISTORY: list[dict] = []          # 最近请求滚动摘要(诊断用,上限 50)
_REQ_HISTORY_LIMIT = 50


@app.get("/healthz")
async def healthz() -> dict[str, bool]:
    return {"ok": True}


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    global _req_no, _LAST_REQUEST
    body = await request.json()
    _req_no += 1
    n = _req_no
    _LAST_REQUEST = body
    print(f"[mock-llm] request #{n} model={body.get('model')!r} "
          f"stream={body.get('stream')!r} msgs={len(body.get('messages') or [])}",
          flush=True)
    model = (body or {}).get("model", "mock-model")
    messages = (body or {}).get("messages") or []
    user_text = _last_user_text(messages)
    created = int(time.time())
    rules, _default = _load_replies()
    # 断言评估:所有命中的规则都算(与"首个命中生效回复"互相独立)
    fields = _request_fields(body)
    _match_keys = [str(r.get("match") or "") for r in rules
                   if _rule_matches(r, user_text, fields)]
    all_text_has = {}
    for key in ("多租断言", "agentserver_pods"):
        all_text_has[key] = key in fields["all_text"]
    with _ASSERTS_LOCK:
        _REQ_HISTORY.append({
            "seq": n, "ts": created, "model": model,
            "last_user": user_text[:200],
            "all_text_has": all_text_has,
            "matches": _match_keys,
        })
        del _REQ_HISTORY[:-_REQ_HISTORY_LIMIT]
    for rule in rules:
        if not _rule_matches(rule, user_text, fields):
            continue
        records = _eval_rule_asserts(rule, fields)
        with _ASSERTS_LOCK:
            _ASSERTS.append({
                "seq": n, "ts": created, "model": model,
                "match": str(rule.get("match") or ""),
                "last_user": user_text[:160],
                "asserts": records,
            })
    reply = None
    for rule in rules:
        if _rule_matches(rule, user_text, fields):
            reply = str(rule.get("reply") or "") or None
            if reply:
                break
    reply = reply or f"你好,我是{model}助手"
    base: dict[str, Any] = {
        "id": f"chatcmpl-mock-{n}",
        "object": "chat.completion",
        "created": created,
        "model": model,
    }
    # 流式请求(OpenAI SSE:data: chunk 行 + data: [DONE])——agentserver
    # 模型配置默认 enable_streaming,非流式 JSON 会被解析成空内容。
    if (body or {}).get("stream"):
        async def sse() -> AsyncIterator[str]:
            def chunk(delta_content: str | None, finish: str | None) -> str:
                return "data: " + json.dumps({
                    **base,
                    "object": "chat.completion.chunk",
                    "choices": [{
                        "index": 0,
                        "delta": (
                            {"role": "assistant"}
                            if delta_content is None
                            else {"content": delta_content}),
                        **({"finish_reason": finish} if finish else {}),
                    }],
                }, ensure_ascii=False) + "\n\n"

            yield chunk(None, None)          # role 首块
            for i in range(0, len(reply), 32):
                yield chunk(reply[i:i + 32], None)
            yield chunk("", "stop")
            yield "data: [DONE]\n\n"

        return StreamingResponse(
            sse(), media_type="text/event-stream",
            headers={"Cache-Control": "no-cache"})
    return JSONResponse({
        **base,
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": reply},
            "finish_reason": "stop",
        }],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    })


@app.get("/assertions")
async def get_assertions() -> dict[str, Any]:
    with _ASSERTS_LOCK:
        rows = list(_ASSERTS)
    failed = 0
    for row in rows:
        for a in row["asserts"]:
            if not a["ok"]:
                failed += 1
    return {"total": len(rows), "failed": failed, "requests": rows}


@app.post("/assertions/reset")
async def reset_assertions() -> dict[str, bool]:
    with _ASSERTS_LOCK:
        _ASSERTS.clear()
    return {"ok": True}


@app.get("/requests/last")
async def last_request() -> dict[str, Any]:
    return _LAST_REQUEST or {}


@app.get("/requests/history")
async def request_history() -> dict[str, Any]:
    """最近请求的滚动摘要(排查"触发串是否到达 LLM"类问题)。"""
    with _ASSERTS_LOCK:
        return {"requests": list(_REQ_HISTORY)}


if __name__ == "__main__":
    port = int(os.environ.get("PORT_MOCK_LLM", "65501"))
    uvicorn.run(app, host=os.environ.get("PORT_MOCK_HOST", "127.0.0.1"),
                port=port, log_level="warning")

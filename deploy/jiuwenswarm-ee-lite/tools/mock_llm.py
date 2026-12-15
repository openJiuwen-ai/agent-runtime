# coding: utf-8
"""Mock LLM:OpenAI 兼容 /v1/chat/completions 假端点(shell 版,常驻进程)。

从 ee-lite e2e tests/helpers/mock_llm.py 移植为独立服务:固定端口(缺省
65501)供 seed_instance.py 的模型模板 api_base 指向,流式/非流式都返回
"mock-llm-reply-<序号>" 固定台词,用于验证 pod → LLM 全链穿透。

启动:python tools/mock_llm.py  (PORT_MOCK_LLM 环境变量可覆盖端口)
"""

import json
import os
import time
from typing import Any, AsyncIterator

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

app = FastAPI()
_req_no = 0


@app.get("/healthz")
async def healthz() -> dict[str, bool]:
    return {"ok": True}


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    global _req_no
    body = await request.json()
    _req_no += 1
    n = _req_no
    print(f"[mock-llm] request #{n} model={body.get('model')!r} "
          f"stream={body.get('stream')!r} msgs={len(body.get('messages') or [])}",
          flush=True)
    model = (body or {}).get("model", "mock-model")
    # 固定台词;model 取请求体,便于从回复内容确认 pod 解析到的模型模板
    reply = f"你好,我是{model}助手"
    created = int(time.time())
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


if __name__ == "__main__":
    port = int(os.environ.get("PORT_MOCK_LLM", "65501"))
    uvicorn.run(app, host=os.environ.get("PORT_MOCK_HOST", "127.0.0.1"),
                port=port, log_level="warning")

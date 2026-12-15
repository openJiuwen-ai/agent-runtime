# coding: utf-8
"""端到端校验:./deploy.sh init / bind 之后,逐项断言全链可用。

七项断言(任一失败即退出码 1,全部通过打印 SUMMARY OK):
  ① 8 个服务 HTTP 存活
  ② 管理面绑定落库:gateway.db 里 模型/Agent 模板 + 实例 Agent 资源 行存在
  ③ runtime scope 已承载并发参数(pod=20 / scope=40)
  ④ 用户面 agent-contexts 对 user1 非空且含本实例绑定(管理面↔运行面绑定可见)
  ⑤ gateway 用户面准入就绪:gateway 库 cluster_identity 行存在
  ⑥ WS 直连 gateway 握手 → connection.ack(平台会话认证通过)
  ⑦ WS 全链聊天 → chat.final 且内容为 mock 固定台词;聊天后 pod 已拉起

用法见 62-e2e.sh。
"""

import argparse
import json
import re
import sqlite3
import subprocess
import sys
import urllib.parse
import urllib.request

import httpx

# 上游用户面代码(经 jiuwenswarm venv 运行;路径随 tip 迁移,当前=
# enterprise_web_server/ 子包)
from jiuwenswarm.channels.web.enterprise_web_server.enterprise_backend import (  # noqa: E402
    Catalog,
)

# GBK 等传统控制台打不出 ⓪/① 以外的新符号——统一 UTF-8 输出,缺字替换
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

PASS, FAIL = "[PASS]", "[FAIL]"
failures = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{PASS if ok else FAIL} {name}" + (f" —— {detail}" if detail else ""))
    if not ok:
        failures.append(name)


def token(idp: str, user: str, pwd: str, surface: str | None = None) -> str:
    headers = {"X-Jiuwen-Web-Surface": surface} if surface else {}
    r = httpx.post(f"{idp}/v1/auth/token",
                   data={"username": user, "password": pwd},
                   headers=headers, timeout=10)
    r.raise_for_status()
    return r.json()["access_token"]


def get_json(url: str, token: str | None = None, surface: str | None = None):
    headers = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if surface:
        headers["X-Jiuwen-Web-Surface"] = surface
    r = httpx.get(url, headers=headers, timeout=10)
    return r.status_code, r.json()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--manager", required=True)
    ap.add_argument("--identity", required=True)
    ap.add_argument("--gateway", required=True)
    ap.add_argument("--runtime", required=True)
    ap.add_argument("--user-backend", required=True)
    ap.add_argument("--user-web", required=True)
    ap.add_argument("--manager-web", required=True)
    ap.add_argument("--mock", required=True)
    ap.add_argument("--gateway-db", required=True)
    ap.add_argument("--manager-db", required=True)
    ap.add_argument("--seed-env", required=True)
    ap.add_argument("--user", default="user1")
    ap.add_argument("--user-password", required=True)
    ap.add_argument("--admin-password", required=True)
    ap.add_argument("--chat-timeout", type=float, default=600.0)
    a = ap.parse_args()

    seed = {}
    for line in open(a.seed_env, encoding="utf-8", errors="replace"):
        m = re.match(r"(\w+)=(.*)", line.strip())
        if m:
            seed[m.group(1)] = m.group(2)
    jid, bot, org = seed.get("SEED_JID", ""), seed.get("SEED_BOT", ""), seed.get("SEED_ORG", "")
    pod_cc = int(seed.get("SEED_POD_CONCURRENCY", "20"))
    scope_cc = int(seed.get("SEED_SCOPE_CONCURRENCY", "40"))
    if not jid:
        print(f"{FAIL} seed.env 缺 SEED_JID —— 先跑 60-seed.sh / deploy.sh bind")
        return 1

    # ⓪ 视图契约校验:Catalog(上游代码)列集合 vs manager.db 视图实际列集合。
    # 不一致 = 上游 tip 演化而 provision_views 未同步——直接列出缺失/多余列名,
    # 比 /ready 503 的 no such column 可定位得多。
    ok0, detail0 = False, ""
    try:
        import sqlite3 as _sq
        conn = _sq.connect(a.manager_db)
        catalog = Catalog(None)   # 仅取 Table 列定义,不连库
        mismatches, checked = [], 0
        for table in catalog.tables():
            expected = [c.name for c in table.columns]
            actual = [r[1] for r in conn.execute(f"PRAGMA table_info({table.name})")]
            checked += 1
            missing = [c for c in expected if c not in actual]
            extra = [c for c in actual if c not in expected]
            if missing or extra:
                mismatches.append(f"{table.name}: 缺{missing} 多{extra}")
        conn.close()
        # 校验范围以 Catalog.tables() 为准(上游可能将某些视图移出契约,
        # 如 agent_definitions;数量随之变化,不做硬编码)
        ok0 = checked > 0 and not mismatches
        detail0 = f"校验 {checked} 个视图; " + ("; ".join(mismatches) if mismatches else "列集合一致")
    except Exception as exc:
        detail0 = f"{type(exc).__name__}: {str(exc)[:140]}"
    check("⓪ 视图契约校验(Catalog 列 vs 视图列)", ok0, detail0)

    # ① 8 服务存活(连接拒绝/超时一律判停止,不抛异常)
    def _alive(url: str) -> bool:
        try:
            return httpx.get(url, timeout=5).status_code < 500
        except Exception:
            return False

    probes = {
        "identity": f"{a.identity}/v1/auth/public_key",
        "manager": f"{a.manager}/docs",
        "runtime": f"{a.runtime}/healthz",
        "gateway": f"{a.gateway}/api/health",
        "user_backend": f"{a.user_backend}/ready",
        "user_web": f"{a.user_web}/",
        "manager_web": f"{a.manager_web}/",
        "mock": f"{a.mock}/healthz",
    }
    alive = {n: _alive(u) for n, u in probes.items()}
    down = [n for n, ok in alive.items() if not ok]
    if down:
        print(f"{FAIL} ① 8 个服务 HTTP 存活 —— 未就绪: {','.join(down)}")
        print(f"{FAIL} SUMMARY:栈未拉起,先执行 ./deploy.sh up 与 ./deploy.sh manager up(或 ./deploy.sh init)")
        return 1
    check("① 8 个服务 HTTP 存活", True, "全部 2xx/3xx")

    admin = token(a.identity, "admin", a.admin_password)
    user1 = token(a.identity, a.user, a.user_password, surface="user")
    ha = {"Authorization": f"Bearer {admin}"}

    # ② 管理面绑定落库(gateway.db)
    ok2, detail2 = False, ""
    try:
        conn = sqlite3.connect(a.gateway_db)
        mt = conn.execute("SELECT COUNT(*) FROM model_template WHERE enabled=1").fetchone()[0]
        at = conn.execute("SELECT COUNT(*) FROM agent_template WHERE enabled=1").fetchone()[0]
        ar = conn.execute(
            "SELECT COUNT(*) FROM instance_agent_resource WHERE resource_id=? AND enabled=1",
            (bot,)).fetchone()[0]
        ci = conn.execute(
            "SELECT cluster_id FROM cluster_identity").fetchall()
        conn.close()
        ok2 = mt >= 1 and at >= 1 and ar >= 1 and any(r[0] == jid for r in ci)
        detail2 = f"模型模板={mt} Agent模板={at} Agent资源={ar} cluster_identity匹配={any(r[0] == jid for r in ci)}"
    except Exception as exc:
        detail2 = f"读 gateway.db 失败: {exc}"
    check("② 管理面绑定落库(模板/资源/cluster_identity)", ok2, detail2)

    # ③ runtime scope 并发参数
    ok3, detail3 = False, ""
    try:
        st, body = get_json(f"{a.runtime}/visualization/scopes")
        scopes = body.get("scopes") or []
        hit = [s for s in scopes
               if s.get("pod_concurrency") == pod_cc
               and s.get("scope_concurrency") == scope_cc]
        ok3 = bool(hit)
        detail3 = "; ".join(
            f"{s['scope_id'][:13]}… pod={s.get('pod_concurrency')} scope={s.get('scope_concurrency')}"
            for s in scopes) or "无活动 scope"
    except Exception as exc:
        detail3 = str(exc)
    check(f"③ runtime scope 并发参数(pod={pod_cc}/scope={scope_cc})", ok3, detail3)

    # ④ 用户面 agent-contexts(管理面↔运行面绑定对 user1 可见)
    ok4, detail4 = False, ""
    try:
        st, body = get_json(f"{a.user_backend}/api/v1/user-console/agent-contexts", user1)
        items = (body.get("data") or {}).get("contexts") or []
        mine = [c for c in items
                if (c.get("cluster_id") or c.get("jiuwenclaw_id")) == jid
                and c.get("bot_id") == bot]
        ok4 = bool(items) and bool(mine)
        detail4 = f"contexts={len(items)} 本实例绑定={len(mine)}" + \
                  (f" agent_name={mine[0]['agent_name']}" if mine else "")
    except Exception as exc:
        detail4 = str(exc)
    check("④ 用户面 agent-contexts 含本实例绑定", ok4, detail4)

    # ⑤⑥ WS 直连 gateway 握手(平台会话认证 + 准入)
    ws_url = (f"{a.gateway.replace('http', 'ws', 1)}/ws"
              f"?user_id={a.user}&bot_id={bot}&group_id={org}")
    ack_ok, ack_detail = False, ""
    import asyncio
    import time as _time
    import websockets
    headers = {
        "Authorization": f"Bearer {user1}",
        "Cookie": f"cluster_id={jid}; jiuwenclaw_id={jid}",
    }

    async def _handshake():
        async with websockets.connect(ws_url, open_timeout=30,
                                      additional_headers=headers) as ws:
            raw = await asyncio.wait_for(ws.recv(), timeout=15)
            frame = json.loads(raw)
            return frame.get("event") == "connection.ack"

    for attempt in range(1, 4):
        try:
            ack_ok = asyncio_run(_handshake())
            ack_detail = "connection.ack" if ack_ok else "握手未收到 connection.ack"
            if ack_ok:
                break
        except Exception as exc:
            ack_detail = f"第{attempt}次 {type(exc).__name__}: {str(exc)[:100]}"
        # cluster_identity 失败读有 30s 节流,bind 后稍等再试
        _time.sleep(12)
    check("⑤ gateway 用户面准入 WS 握手", ack_ok, ack_detail)

    # ⑦ 全链聊天 → chat.final(mock 台词)+ pod 拉起
    session = f"e2e-{__import__('time').time()}"
    chat_ok, chat_detail, pods_after = False, "", 0
    try:
        proc = subprocess.run(
            [sys.executable,
             __file__.replace("e2e_check.py", "chat_ws.py"),
             "--ws-url", f"{a.user_web.replace('http', 'ws', 1)}/ws"
                         f"?user_id={a.user}&bot_id={bot}&group_id={org}",
             "--token", user1, "--jid", jid,
             "--session-id", session, "--req-id", f"e2e-{session}",
             "--content", "端到端验证固定台词",
             "--timeout", str(a.chat_timeout)],
            capture_output=True, text=True, timeout=a.chat_timeout + 30)
        out = (proc.stdout or "") + (proc.stderr or "")
        m = re.search(r"final content: (.*)", out)
        content = m.group(1) if m else ""
        chat_ok = "final content" in out and "你好,我是" in content \
            and "mock-model" in content
        chat_detail = content[:60] or out[-160:]
        st, body = get_json(f"{a.runtime}/visualization/scopes")
        pods_after = sum(s.get("pods") or 0 for s in (body.get("scopes") or []))
    except Exception as exc:
        chat_detail = f"{type(exc).__name__}: {str(exc)[:150]}"
    check("⑥ WS 全链聊天 → chat.final(mock 台词)", chat_ok, chat_detail)
    check("⑦ 聊天后 agentserver pod 已拉起", pods_after >= 1, f"pods={pods_after}")

    print()
    if failures:
        print(f"SUMMARY FAIL({len(failures)}): {'; '.join(failures)}")
        return 1
    print("SUMMARY OK —— 端到端链路可用")
    return 0


def asyncio_run(coro):
    import asyncio
    return asyncio.run(coro)


if __name__ == "__main__":
    raise SystemExit(main())

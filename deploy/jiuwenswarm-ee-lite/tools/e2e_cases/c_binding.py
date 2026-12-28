# coding: utf-8
"""绑定层用例:管理面是否把实例链完整落库(gateway.db + 用户面可见性)。"""

from e2e_cases import e2e_case


@e2e_case(id="binding/gateway-db",
          title="管理面绑定落库(模板/资源/cluster_identity)",
          phase="binding",
          requires=("infra",))
def check_gateway_db(ctx):
    """gateway.db 里:启用的模型/Agent 模板、本实例的 Agent 资源(A 与多租
    用例的 B)、cluster_identity 与 seed jid 匹配——缺一即绑定不完整。"""
    conn = ctx.gateway_db()
    mt = conn.execute("SELECT COUNT(*) FROM model_template WHERE enabled=1").fetchone()[0]
    at = conn.execute("SELECT COUNT(*) FROM agent_template WHERE enabled=1").fetchone()[0]
    ar = conn.execute(
        "SELECT COUNT(*) FROM instance_agent_resource WHERE resource_id=? AND enabled=1",
        (ctx.bot,)).fetchone()[0]
    bot2 = ctx.seed.get("SEED_BOT2", "")
    ar2 = 0
    if bot2:
        ar2 = conn.execute(
            "SELECT COUNT(*) FROM instance_agent_resource WHERE resource_id=? AND enabled=1",
            (bot2,)).fetchone()[0]
    ci = conn.execute(
        "SELECT cluster_id FROM cluster_identity").fetchall()
    conn.close()
    ci_ok = any(r[0] == ctx.jid for r in ci)
    ok = mt >= 1 and at >= 1 and ar >= 1 and ci_ok and (not bot2 or ar2 >= 1)
    detail = (f"模型模板={mt} Agent模板={at} Agent资源={ar}"
              + (f" AgentB资源={ar2}" if bot2 else "")
              + f" cluster_identity匹配={ci_ok}")
    return ok, detail


@e2e_case(id="binding/user-console-contexts",
          title="用户面 agent-contexts 含本实例绑定",
          phase="binding",
          requires=("infra",))
def check_user_console_contexts(ctx):
    """带 user1 token 走正式 API(等价前端登录后拉 agent 列表的请求)。

    全员绑定下 user1 应同时看到 Agent A 与多租用例的 Agent B。
    """
    st, body = ctx.get_json(
        f"{ctx.args.user_backend}/api/v1/user-console/agent-contexts",
        token=ctx.user_token)
    items = (body.get("data") or {}).get("contexts") or []
    mine_cluster = [c for c in items
                    if (c.get("cluster_id") or c.get("jiuwenclaw_id")) == ctx.jid]
    mine = [c for c in mine_cluster if c.get("bot_id") == ctx.bot]
    bots_seen = {c.get("bot_id") for c in mine_cluster}
    ok = bool(items) and bool(mine)
    detail = (f"contexts={len(items)} 本实例绑定={len(mine)}"
              + (f" agent_name={mine[0]['agent_name']}" if mine else ""))
    bot2 = ctx.seed.get("SEED_BOT2", "")
    if bot2:
        has_b = bot2 in bots_seen
        ok = ok and has_b
        detail += f" AgentB可见={has_b}"
    return ok, detail

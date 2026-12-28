# coding: utf-8
"""多租隔离用例:租户三元组 (用户, Agent, 组织) 的任一变化都必须使用
各自独立的工作空间。

背景:agentserver(scope)按全员可用设计由所有用户共享——隔离发生在
工作空间层,workspace 路径会随系统提示词进入 LLM 请求。mock LLM 的
断言能力(config/mock_llm_replies.json 的 asserts 字段,正则匹配请求
字段)把它捕获下来;用例顺序执行四组对话,每组开始前重置断言记录、
结束后取走本组捕获,最后断言四组工作空间路径两两不同。
"""

import logging
from itertools import combinations

import httpx

from e2e_cases import e2e_case

logger = logging.getLogger(__name__)

_TRIGGER = "多租断言"
_WS_NAME = "workspace_path"


def _capture_workspaces(mock: str) -> list[str]:
    """取本轮(自上次 reset 起)mock LLM 捕获的全部工作空间路径。"""
    data = httpx.get(f"{mock}/assertions", timeout=10).json()
    out = []
    for row in data.get("requests") or []:
        for a in row.get("asserts") or []:
            if a.get("name") == _WS_NAME and a.get("ok") and a.get("captured"):
                out.append(a["captured"])
    return out


@e2e_case(id="e2e/multi-tenant",
          title="多租隔离:用户/Agent/组织 任一变化 → 工作空间路径互不相同",
          phase="e2e",
          requires=("infra",))
def check_multi_tenant(ctx):
    if not (ctx.seed.get("SEED_BOT2") and ctx.seed.get("SEED_ORG2")):
        return True, "SKIP: seed 无多租数据(SEED_BOT2/SEED_ORG2 缺失,旧种子)"

    mock = ctx.args.mock.rstrip("/")
    user2_token = ctx.mint_token(
        "user2", ctx.seed.get("SEED_USER2_PASSWORD") or "user2")

    combos = [
        ("user1+AgentA+org1", ctx.user_token, "user1", ctx.bot, ctx.org),
        ("user2+AgentA+org1", user2_token, "user2", ctx.bot, ctx.org),
        ("user1+AgentB+org1", ctx.user_token, "user1",
         ctx.seed["SEED_BOT2"], ctx.org),
        ("user1+AgentA+org2", ctx.user_token, "user1", ctx.bot,
         ctx.seed["SEED_ORG2"]),
    ]

    per_combo: list[tuple[str, list[str]]] = []
    for i, (label, token, uid, bot, group) in enumerate(combos, 1):
        httpx.post(f"{mock}/assertions/reset", timeout=10).raise_for_status()
        ctx.run_chat_as(token, uid, bot, group,
                        session_id=f"multi-tenant-{i}",
                        content=f"{_TRIGGER}-{i}:{label}")
        captured = _capture_workspaces(mock)
        per_combo.append((label, sorted(set(captured))))

    # 完整路径打印(供人工核对;断言只看结论)
    for label, ws in per_combo:
        logger.info("[multi-tenant] %s 捕获 %d 条工作空间路径:", label, len(ws))
        for p in ws:
            logger.info("    %s", p)

    # ① 四组都必须捕获到工作空间路径
    missing = [label for label, ws in per_combo if not ws]
    if missing:
        return False, (f"未捕获工作空间路径的组合: {missing}"
                       f"(检查 mock LLM 断言规则/系统提示词是否带路径)")

    import re as _re

    def _profile_tag(path: str) -> str:
        """工作空间路径里的租户段:profile_<hash>(租户隔离的直接证据)。"""
        m = _re.search(r"profile_([0-9a-fA-F]{8,})", path)
        return f"profile_{m.group(1)[:12]}" if m else path[-28:]

    # ② 四组的路径集合两两不相交
    overlap = []
    for (idx_a, combo_a), (idx_b, combo_b) in combinations(list(enumerate(per_combo)), 2):
        shared = set(combo_a[1]) & set(combo_b[1])
        if shared:
            overlap.append(f"{combo_a[0]}={combo_b[0]}:{sorted(shared)[0]}")

    # ③ 租户工作空间隔离的硬证据:profile 段两两不同
    profiles = {label: {_profile_tag(p) for p in ws} for label, ws in per_combo}
    prof_overlap = []
    for (name_a, set_a), (name_b, set_b) in combinations(list(profiles.items()), 2):
        shared = set_a & set_b
        if shared:
            prof_overlap.append(f"{name_a}={name_b}:{sorted(shared)[0]}")

    detail = "; ".join(
        f"{label} → {sorted(profiles[label])[0]}" for label in profiles)
    if overlap:
        detail += f"; 路径重叠: {overlap}"
    if prof_overlap:
        detail += f"; profile 重叠(租户未隔离): {prof_overlap}"
    return not overlap and not prof_overlap, detail

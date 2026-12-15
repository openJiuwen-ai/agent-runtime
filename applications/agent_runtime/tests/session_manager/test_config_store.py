# coding: utf-8
"""Config 层测试（scope 重构版）：全量 config_sync / resolve 快照匹配 /
eager 预热推送 / A-B 类扩散 / 409 / 红线（场景 M）。"""

from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest

from agent_runtime.errors import ConfigNotFound, ConfigSyncBusy, InvalidParams
from tests.conftest import requires_lua, split_sync_payload

SCOPE = "scope-main"


def _payload(templates: list[dict], scopes: list[dict]) -> dict:
    """legacy 内联模板构造 → 三段式载荷(wire 独占;转换器见 conftest)。"""
    return split_sync_payload(templates, scopes)


def _tpl(template_id: str, **overrides) -> dict:
    return {"template_id": template_id, "agent_image": "agentserver:1.0",
            **overrides}


def _scope(scope_id: str, template_id: str, index: int = 0,
           expr: str | None = None, **extra) -> dict:
    body = {"scope_id": scope_id, "index": index,
            "template_id": template_id, "routing_rules": expr or ""}
    body.update(extra)
    return body


# -------------------------------------------------------------- resolve / 快照

@requires_lua
async def test_resolve_matches_rule_and_returns_scope_id(runtime):
    """表达式命中的 scope 返回 (scope_id, Template);不再产生 per-scope 缓存键。

    表达式含 and/or/括号/not in 任意组合(新 wire 格式的核心语义)。
    """
    await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-vip"), _tpl("tpl-fb")],
        [
            _scope("vip", "tpl-vip", index=0, expr=(
                "user_id in ('u1') or "
                "(group_id in ('ga') and bot_id not in ('banned'))"
            )),
            _scope("fallback", "tpl-fb", index=100),
        ],
    ))
    scope_id, template = await runtime.config_store.resolve("u1", "other", "bot")
    assert scope_id == "vip" and template.template_id == "tpl-vip"     # or 左支
    scope_id, template = await runtime.config_store.resolve("u2", "ga", "bot")
    assert scope_id == "vip"                                          # or 右支(and)
    # 通配兜底:and 右支 bot 被排除且左支不命中
    scope_id, template = await runtime.config_store.resolve("u2", "ga", "banned")
    assert scope_id == "fallback" and template.template_id == "tpl-fb"
    # 旧 per-scope resolve 缓存键不复存在
    keys = await runtime.sm_state.redis.keys(
        f"{runtime.sm_state.prefix}scope:*:config")
    assert keys == []


@requires_lua
async def test_resolve_no_match_raises_config_not_found(runtime):
    """无通配 scope 且规则不命中 → ConfigNotFound(503)。"""
    await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-1")],
        [_scope("scoped", "tpl-1", expr="bot_id in ('b1')")],
    ))
    with pytest.raises(ConfigNotFound):
        await runtime.config_store.resolve("u1", "g", "b-other")


def test_scope_row_with_braces_skipped(caplog):
    """手改 DB 造出含 {/} 的 scope_id(写路径有白名单挡不住直改)→ 行按损坏
    跳过并告警——{/} 会截断键前缀的 hash tag,破坏 Redis Cluster 同槽性。"""
    from agent_runtime.session_manager.config_store import _scope_from_row

    class _Row:  # 手改 DB 造出的坏行
        scope_id = "bad}scope"
        match_index = 1
        template_id = "tpl-1"
        routing_rules = ""

    with caplog.at_level("WARNING"):
        assert _scope_from_row(_Row()) is None
    assert any(
        "row corrupt" in rec.message and "bad}scope" in rec.message
        for rec in caplog.records
    )


@requires_lua
async def test_resolve_rebuilds_snapshot_after_flush(runtime):
    """快照被清(冷启动/FLUSH)→ 首次 resolve 从 DB 重建,结果一致。"""
    await runtime.seed_template()
    first = await runtime.config_store.resolve("u1", "grp", "bot")
    await runtime.sm_state.redis.delete(runtime.sm_state.k.routing_snapshot())
    runtime.config_store._snapshot = None   # 同时清进程内 memo
    second = await runtime.config_store.resolve("u1", "grp", "bot")
    assert first[0] == second[0] == SCOPE
    assert await runtime.sm_state.routing_snapshot_raw()


@requires_lua
async def test_index_order_first_fit(runtime):
    """index 从小到大 first-fit:前面的通配 scope 恒先命中。"""
    await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-a"), _tpl("tpl-b")],
        [
            _scope("precise", "tpl-b", index=10, expr="user_id in ('u-admin')"),
            _scope("broad", "tpl-a", index=1, expr="group_id in ('ga', 'gb')"),
        ],
    ))
    # u-admin 命中 precise?不——broad(index=1)在前且 g∈{ga,gb} 先命中
    scope_id, _ = await runtime.config_store.resolve("u-admin", "ga", "bot")
    assert scope_id == "broad"
    # ga 之外的 group 落到 precise(index=10)
    scope_id, _ = await runtime.config_store.resolve("u-admin", "gx", "bot")
    assert scope_id == "precise"


# -------------------------------------------------------------- config_sync 落库 / 替换

@requires_lua
async def test_config_sync_full_replace_and_validation(runtime):
    store = runtime.config_store
    await store.config_sync(_payload(
        [_tpl("a"), _tpl("b")],
        [_scope("s-a", "a"), _scope("s-b", "b")],
    ))
    scopes = {s.scope_id: s for s in await store.list_scopes()}
    assert set(scopes) == {"s-a", "s-b"}
    # 全量替换:消失的 template/scope 被删,留存的更新
    result = await store.config_sync(_payload(
        [_tpl("b", agent_image="img:b2")],
        [_scope("s-b", "b", index=7)],
    ))
    assert result["ok"] is True
    assert result["templates_deleted"] == 1 and result["scopes_deleted"] == 1
    assert await store.get_template("a") is None
    assert (await store.get_template("b")).agent_image == "img:b2"
    remaining = {s.scope_id: s for s in await store.list_scopes()}
    assert set(remaining) == {"s-b"} and remaining["s-b"].index == 7


@requires_lua
async def test_config_sync_scope_lifecycle_presence_and_expiry(runtime):
    """生命周期 = 存在性 + expires_at(2026-09-drop-enabled-fields):

    - enabled=false 的 scope 视为缺席(不落库,resolve 落下一个);
    - 过期 scope 落库但不参与 resolve,推 min_idle=0 不预热;
    - 生效 scope 正常全量推送。
    """
    store = runtime.config_store
    now = datetime.now(timezone.utc)
    past = (now - timedelta(hours=1)).isoformat().replace("+00:00", "Z")
    future = (now + timedelta(days=1)).isoformat().replace("+00:00", "Z")
    await store.config_sync(_payload(
        [_tpl("tpl-1"), _tpl("tpl-fb")],
        [
            _scope("s-off", "tpl-1", index=0, enabled=False),
            _scope("s-exp", "tpl-1", index=1, expires_at=past),
            _scope("s-ok", "tpl-1", index=2, expires_at=future,
                   expr="user_id in ('u-ok')"),
            _scope("fallback", "tpl-fb", index=100),
        ],
    ))
    by_id = {s.scope_id: s for s in await store.list_scopes()}
    # enabled=false → 缺席:不落库
    assert "s-off" not in by_id
    assert by_id["s-exp"].expires_at is not None
    assert by_id["s-ok"].expires_at is not None

    scope_id, _ = await store.resolve("u-ok", "g", "b")
    assert scope_id == "s-ok"
    scope_id, _ = await store.resolve("other", "g", "b")
    assert scope_id == "fallback"

    # 过期 scope 推 min_idle=0,不带 pod_spec(不预热);生效 scope 带全量
    pushed = {sid: (pool, spec) for sid, pool, spec in runtime.pool_pushes}
    assert "s-off" not in pushed                       # 缺席 = 无推送面
    assert pushed["s-exp"][0]["min_idle_pods"] == 0
    assert pushed["s-exp"][1] is None
    assert pushed["s-ok"][1] is not None


@requires_lua
async def test_config_sync_rejects_legacy_payload(runtime):
    with pytest.raises(InvalidParams):
        await runtime.config_store.config_sync(
            {"kind": "template", "op": "create", "template_id": "x"})
    with pytest.raises(InvalidParams):
        await runtime.config_store.config_sync(
            {"kind": "routing_rule", "op": "sync", "rules": []})


@requires_lua
async def test_config_sync_validation_errors(runtime):
    store = runtime.config_store
    with pytest.raises(InvalidParams):   # templates/scopes 必须是 list
        await store.config_sync({"templates": {}, "scopes": []})
    with pytest.raises(InvalidParams):   # 模板缺 template_id
        await store.config_sync({"templates": [{"agent_image": "i"}], "scopes": []})
    with pytest.raises(InvalidParams):   # scope 引用未知模板
        await store.config_sync(_payload([_tpl("t")], [_scope("s", "nope")]))
    with pytest.raises(InvalidParams):   # scope_id 含 ':'(Redis 键非法)
        await store.config_sync(_payload([_tpl("t")], [_scope("a:b", "t")]))
    with pytest.raises(InvalidParams):   # 重复 scope_id
        await store.config_sync(_payload(
            [_tpl("t")], [_scope("s", "t"), _scope("s", "t")]))
    with pytest.raises(InvalidParams):   # 表达式语法错误(锁外校验,DB/Redis 未动)
        await store.config_sync(_payload(
            [_tpl("t")], [_scope("s", "t", expr="user_id in ('a' and")]))
    with pytest.raises(InvalidParams):   # 旧结构化格式(list)已废弃
        await store.config_sync(_payload(
            [_tpl("t")], [{"scope_id": "s", "index": 0, "template_id": "t",
                           "routing_rules": [{"expressions": []}]}]))


def _sidecar(name: str, port: int) -> dict:
    """最小 sidecar 构造(tcp 探针需端口)。"""
    return {"name": name, "image": f"{name}:1", "port": port,
            "readiness_probe_type": "tcp"}


def _init_payload(tid: str, sidecars: list[dict]) -> dict:
    payload = _payload([_tpl(tid, sidecars=sidecars)], [_scope(SCOPE, tid)])
    payload["templates"][0]["init_sidecar_container_ids"] = [
        f"c-{tid}-sc{i}" for i in range(len(sidecars))]
    return payload


@requires_lua
async def test_config_sync_init_sidecars_roundtrip_and_order(runtime):
    """init 标记下发后读回:保序进 Template.init_sidecars,其余仍在 sidecars。"""
    sidecars = [_sidecar("alpha", 9100), _sidecar("beta", 9101),
                _sidecar("gamma", 9102)]
    payload = _payload(
        [_tpl("tpl-init", sidecars=sidecars)], [_scope(SCOPE, "tpl-init")])
    # 显式声明与 sidecar 顺序不同的 init 序列(sc2, sc0),验证保序而非 name 排序
    payload["templates"][0]["init_sidecar_container_ids"] = [
        "c-tpl-init-sc2", "c-tpl-init-sc0"]
    for container in payload["containers"]:
        if container["container_id"] in (
                "c-tpl-init-sc2", "c-tpl-init-sc0"):
            container["restartPolicy"] = "Always"

    await runtime.config_store.config_sync(payload)
    template = await runtime.config_store.get_template("tpl-init")
    assert template is not None
    assert [sc["name"] for sc in template.init_sidecars] == ["gamma", "alpha"]
    assert [sc["restart_policy"] for sc in template.init_sidecars] == [
        "Always", "Always"]
    assert [sc["name"] for sc in template.sidecars] == ["beta"]


@pytest.mark.parametrize("init_ids,error", [
    ("c-tpl-init-sc0", "must be a list of container ids"),
    (["c-tpl-init-sc0", "c-tpl-init-sc0"], "has duplicates"),
    (["c-unbound"], "must also be listed in sidecar_container_ids"),
])
@requires_lua
async def test_config_sync_init_sidecars_rejects_bad_payload(
        runtime, init_ids, error):
    payload = _payload(
        [_tpl("tpl-init", sidecars=[_sidecar("alpha", 9100)])],
        [_scope(SCOPE, "tpl-init")])
    payload["templates"][0]["init_sidecar_container_ids"] = init_ids
    with pytest.raises(InvalidParams, match=error):
        await runtime.config_store.config_sync(payload)


@requires_lua
async def test_config_sync_rejects_duplicate_sidecar_names_with_init(runtime):
    """同名不同 container_id 的 sidecar:标记其一 init 也不能静默吞掉另一个。"""
    payload = _payload(
        [_tpl("tpl-dup", sidecars=[_sidecar("agent", 9100),
                                   _sidecar("agent", 9101)])],
        [_scope(SCOPE, "tpl-dup")])
    # 只标记 sc0:修复前 init_names={"agent"} 会把未标记的 sc1 一并剔除,
    # 重名检测被绕过且 sc1 静默丢失。
    payload["templates"][0]["init_sidecar_container_ids"] = ["c-tpl-dup-sc0"]
    with pytest.raises(InvalidParams, match="duplicate container names"):
        await runtime.config_store.config_sync(payload)


@requires_lua
async def test_config_sync_rejects_non_always_init_restart_policy(runtime):
    """k8s 对 initContainers 只接受 restartPolicy=Always。"""
    payload = _init_payload("tpl-rp", [_sidecar("helper", 9100)])
    for container in payload["containers"]:
        if container["container_id"] == "c-tpl-rp-sc0":
            container["restartPolicy"] = "OnFailure"
    with pytest.raises(InvalidParams, match="restart_policy"):
        await runtime.config_store.config_sync(payload)


@requires_lua
async def test_config_sync_missing_wildcard_warns_but_applies(runtime, caplog):
    """缺通配 scope → 仅 WARNING 放行,响应 wildcard_present=False。"""
    with caplog.at_level("WARNING", logger="agent_runtime.session_manager"):
        result = await runtime.config_store.config_sync(_payload(
            [_tpl("t")],
            [_scope("s", "t", expr="group_id in ('g')")],
        ))
    assert result["ok"] is True and result["wildcard_present"] is False
    assert any("NO wildcard scope" in r.message for r in caplog.records)


@requires_lua
async def test_config_sync_idempotent_replay(runtime):
    """同载荷重放:affected_scopes 为空,行为不变。"""
    await runtime.seed_template()
    result = await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-1", agent_image="agentserver:1.0")],
        [_scope(SCOPE, "tpl-1")],
    ))
    assert result["affected_scopes"] == []
    scope_id, template = await runtime.config_store.resolve("u", "grp", "bot")
    assert scope_id == SCOPE and template.agent_image == "agentserver:1.0"


# -------------------------------------------------------------- eager 预热(需求核心)

@requires_lua
async def test_config_sync_warms_min_idle_without_request(runtime):
    """config_sync 后(无任何 route)autoscale 一拍即为 scope 预热 min_idle 热备。"""
    await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-1", min_idle_pods=1, scope_concurrency=4)],
        [_scope(SCOPE, "tpl-1")],
    ))
    # RM scope config 已被主动写入(含 pod_spec_json/deploy_ver)
    cfg = await runtime.rm_state.load_scope_config(SCOPE)
    assert cfg.get("min_idle_pods") == "1" and cfg.get("pod_spec_json")
    # autoscale 一拍 → FakeK8s 长出 1 个热备 Pod 入 idle 池
    await runtime.rm_sweeper.autoscale_once()
    idle = await runtime.rm_state.idle_pods(SCOPE)
    assert len(idle) == 1


@requires_lua
async def test_config_sync_pushes_all_surviving_scopes(runtime):
    """每个存活 scope(含从未 route 的)都推池参数 + pod_spec。"""
    runtime.pool_pushes.clear()
    await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-1"), _tpl("tpl-2")],
        [_scope("s-1", "tpl-1"), _scope("s-2", "tpl-2")],
    ))
    pushed = {sid for sid, _, _ in runtime.pool_pushes}
    assert pushed == {"s-1", "s-2"}
    assert all(spec is not None for _, _, spec in runtime.pool_pushes)


@requires_lua
async def test_deleted_scope_gets_min_idle_zero(runtime):
    """scope 从下发列表消失 → 推 min_idle=0(停预热自然排空),无强制驱逐。"""
    await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-1"), _tpl("tpl-2")],
        [_scope("s-keep", "tpl-1"), _scope("s-drop", "tpl-2")],
    ))
    runtime.pool_pushes.clear()
    await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-1")],
        [_scope("s-keep", "tpl-1")],
    ))
    drop_pushes = [p for p in runtime.pool_pushes if p[0] == "s-drop"]
    assert len(drop_pushes) == 1
    pool, spec = drop_pushes[0][1], drop_pushes[0][2]
    assert pool["min_idle_pods"] == 0 and spec is None
    # 退役标记（2026-11）：RM 侧 reconcile 凭它在排空后删 config + 出索引，
    # 否则被删 scope 的 config 永久留库、每拍都被遍历/重推
    assert pool["retired"] == 1


async def test_expired_scope_push_is_not_marked_retired(runtime):
    """过期 scope 推 min_idle=0 但**不**退役——它仍在载荷里（落库、可续期）。

    红线：retired 只由「从载荷消失」触发（扩散③，含 enabled=false 的缺席）；
    把「过期」也算退役会让 RM 删掉 config，续期后要等下一次 config_sync
    才能冷启。
    """
    past = (datetime.now(timezone.utc) - timedelta(hours=1)
            ).isoformat().replace("+00:00", "Z")
    await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-1"), _tpl("tpl-fb")],
        [_scope("s-exp", "tpl-1", index=0, expires_at=past),
         _scope("fallback", "tpl-fb", index=100)],
    ))
    pushes = [p for p in runtime.pool_pushes if p[0] == "s-exp"]
    assert pushes and int(pushes[-1][1]["min_idle_pods"]) == 0
    assert pushes[-1][2] is None                       # 不预热
    assert not pushes[-1][1].get("retired")


# -------------------------------------------------------------- A/B 类扩散(沿用语义)

@requires_lua
async def test_config_sync_b_class_takes_effect_via_snapshot(runtime):
    """B 类(策略参数):快照覆盖即生效,新 route 立即用新值。"""
    await runtime.seed_template(session_ttl=60)
    _, template = await runtime.config_store.resolve("u", "grp", "bot")
    assert template.session_ttl == 60
    runtime.pool_pushes.clear()
    await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-1", session_ttl=120)],
        [_scope(SCOPE, "tpl-1")],
    ))
    _, template = await runtime.config_store.resolve("u", "grp", "bot")
    assert template.session_ttl == 120
    # B 类也推池参数(带 pod_spec,服务 eager 预热)
    assert runtime.pool_pushes and runtime.pool_pushes[-1][2] is not None


@requires_lua
async def test_config_sync_message_timeout_dropped_silently(runtime):
    """message_timeout 已删(2026-09):老发送方载荷残留该键 → 静默忽略不 400。

    白名单解析只认 TEMPLATE_LEVEL_FIELDS,未知键零副作用(与 max_pods 同款);
    ok=True 同时证明写路径无该列(否则 INSERT 缺列即失败)。
    """
    payload = _payload([_tpl("tpl-1")], [_scope(SCOPE, "tpl-1")])
    payload["templates"][0]["message_timeout"] = 10
    result = await runtime.config_store.config_sync(payload)
    assert result["ok"] is True
    _, template = await runtime.config_store.resolve("u", "grp", "bot")
    assert template.template_id == "tpl-1"
    assert not hasattr(template, "message_timeout")


@requires_lua
async def test_config_sync_a_class_sunsets_old_pods(runtime):
    """A 类(镜像变更):deploy_ver 变 → 软摘除老版本 Pod + 新 route 扩新版本。"""
    await runtime.seed_template(agent_image="agentserver:1.0")
    await runtime.route("sess_1")
    pod_ids = await runtime.sm_state.scope_pod_ids(SCOPE)
    assert pod_ids

    runtime.pool_pushes.clear()
    await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-1", agent_image="agentserver:2.0")],
        [_scope(SCOPE, "tpl-1")],
    ))
    # 老版本 Pod 被软摘除出候选集(不再接新 session;存量会话不受影响)
    assert await runtime.sm_state.scope_pod_ids(SCOPE) == []
    assert await runtime.sm_state.redis.exists(
        runtime.sm_state.k.session("sess_1")
    )
    # 推送附带新 deploy 字段;RM 已收到新 deploy_ver
    assert runtime.pool_pushes and runtime.pool_pushes[-1][2] is not None
    cfg = await runtime.rm_state.load_scope_config(SCOPE)
    assert cfg.get("deploy_ver")
    # 下次 route → 扩新镜像 Pod
    result = await runtime.route("sess_2")
    new_ver = await runtime.sm_state.pod_deploy_ver(SCOPE, result["pod_id"])
    assert new_ver == cfg["deploy_ver"]


@requires_lua
async def test_config_sync_scope_template_switch_sunsets(runtime):
    """scope 换引用模板(两模板自身未变)且 deploy_ver 不同 → 同样按 A 类日落。"""
    await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-a", agent_image="img:a"), _tpl("tpl-b", agent_image="img:b")],
        [_scope(SCOPE, "tpl-a")],
    ))
    await runtime.route("sess_1")
    assert await runtime.sm_state.scope_pod_ids(SCOPE)
    await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-a", agent_image="img:a"), _tpl("tpl-b", agent_image="img:b")],
        [_scope(SCOPE, "tpl-b")],
    ))
    assert await runtime.sm_state.scope_pod_ids(SCOPE) == []


# -------------------------------------------------------------- 路由性排除日落(亲和保持,#152)

@requires_lua
async def test_config_sync_index_reorder_no_bump_no_migrate(runtime):
    """index 重排(不排除命中)→ 不 bump 不日落,存量会话零打扰留原池。

    路径 A(#152):vip(10)/team(20) 双命中身份旧会话落 vip;team.index 改 5
    后新会话进 team,旧会话继续原 Pod。
    """
    await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-vip"), _tpl("tpl-team")],
        [_scope("vip", "tpl-vip", index=10),
         _scope("team", "tpl-team", index=20)],
    ))
    first = await runtime.route("sess_1")
    runtime.gen_bumps.clear()

    await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-vip"), _tpl("tpl-team")],
        [_scope("vip", "tpl-vip", index=10),
         _scope("team", "tpl-team", index=5)],
    ))
    # 重排不触发日落:vip/team 均无 bump、无排空纪元
    assert runtime.gen_bumps == []
    assert await runtime.rm_state.drain_until("vip") is None
    assert await runtime.rm_state.drain_until("team") is None
    # 旧会话亲和保持:同 Pod 同 scope;新会话(first-fit)进 team
    again = await runtime.route("sess_1")
    assert again["pod_id"] == first["pod_id"]
    binding = await runtime.sm_state.redis.hgetall(
        runtime.sm_state.k.session("sess_1"))
    assert binding[b"scope_id"] == b"vip"
    fresh = await runtime.route("sess_2")
    binding2 = await runtime.sm_state.redis.hgetall(
        runtime.sm_state.k.session("sess_2"))
    assert binding2[b"scope_id"] == b"team"
    assert fresh["pod_id"] != first["pod_id"]


@requires_lua
async def test_config_sync_routing_rules_change_bumps_with_drain(runtime):
    """expr 变化(失权)→ bump gen + 软摘候选集 + 排空纪元生效(时序自证)。

    drain_until 非空本身证明 bump 先于扩散① push——纪元戳记要求 push 时刻
    gen lag 已形成;反序则永远不戳。
    """
    await runtime.seed_template()
    await runtime.route("sess_1")
    assert await runtime.sm_state.scope_pod_ids(SCOPE)
    runtime.gen_bumps.clear()

    await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-1")],
        [_scope(SCOPE, "tpl-1", expr="user_id in ('someone-else')")],
    ))
    assert runtime.gen_bumps == [SCOPE]
    # 老代 Pod 被软摘出候选集(新会话不再 first-fit 落上)
    assert await runtime.sm_state.scope_pod_ids(SCOPE) == []
    # 排空纪元已戳(bump→push 时序正确的唯一可观测证据)
    assert await runtime.rm_state.drain_until(SCOPE) is not None
    # 存量会话绑定仍在(窗口内继续原池)
    assert await runtime.sm_state.redis.exists(
        runtime.sm_state.k.session("sess_1"))
    # 同载荷重放(幂等)不重复 bump,纪元仍活跃(首因定窗,不重戳)
    runtime.gen_bumps.clear()
    await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-1")],
        [_scope(SCOPE, "tpl-1", expr="user_id in ('someone-else')")],
    ))
    assert runtime.gen_bumps == []
    assert await runtime.rm_state.drain_until(SCOPE) is not None


@requires_lua
async def test_config_sync_disable_scope_bumps_with_drain(runtime):
    """残留 enabled=false → 视为缺席 = 删除路径(2026-09-drop-enabled-fields):
    bump + 排空纪元;新会话立即兜底。「禁用」的正确表达即从载荷删除。"""
    await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-1"), _tpl("tpl-fb")],
        [_scope(SCOPE, "tpl-1", index=0, expr="group_id in ('grp')"),
         _scope("scope-fb", "tpl-fb", index=100)],
    ))
    old = await runtime.route("sess_1")
    runtime.gen_bumps.clear()

    await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-1"), _tpl("tpl-fb")],
        [_scope(SCOPE, "tpl-1", index=0, expr="group_id in ('grp')",
                enabled=False),
         _scope("scope-fb", "tpl-fb", index=100)],
    ))
    assert runtime.gen_bumps == [SCOPE]
    assert await runtime.rm_state.drain_until(SCOPE) is not None
    # 禁用 scope 推 min_idle=0 停预热(无 pod_spec)
    disable_pushes = [p for p in runtime.pool_pushes if p[0] == SCOPE]
    assert disable_pushes and disable_pushes[-1][2] is None
    assert int(disable_pushes[-1][1]["min_idle_pods"]) == 0
    # 窗口内旧会话继续原 Pod;新会话落兜底
    again = await runtime.route("sess_1")
    assert again["pod_id"] == old["pod_id"]
    fresh = await runtime.route("sess_2")
    binding = await runtime.sm_state.redis.hgetall(
        runtime.sm_state.k.session("sess_2"))
    assert binding[b"scope_id"] == b"scope-fb"


@requires_lua
async def test_config_sync_expires_at_shortened_bumps_with_drain(runtime):
    """expires_at 缩短到已过(生效→失效的唯一保留翻转)→ routing_excluded
    仍触发:bump + 排空纪元 + 候选软摘(enabled 删除后的生命周期自证)。"""
    now = datetime.now(timezone.utc)
    future = (now + timedelta(days=1)).isoformat().replace("+00:00", "Z")
    past = (now - timedelta(hours=1)).isoformat().replace("+00:00", "Z")
    await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-1")],
        [_scope(SCOPE, "tpl-1", index=0, expires_at=future)],
    ))
    await runtime.route("sess_1")
    assert await runtime.sm_state.scope_pod_ids(SCOPE)
    runtime.gen_bumps.clear()

    await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-1")],
        [_scope(SCOPE, "tpl-1", index=0, expires_at=past)],
    ))
    assert runtime.gen_bumps == [SCOPE]
    assert await runtime.sm_state.scope_pod_ids(SCOPE) == []
    assert await runtime.rm_state.drain_until(SCOPE) is not None


@requires_lua
async def test_config_sync_deleted_scope_bumps_once(runtime):
    """删除 scope → bump + 推 min_idle=0(带 session_ttl);重放不重复 bump。"""
    await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-1"), _tpl("tpl-keep")],
        [_scope("s-drop", "tpl-1"), _scope("s-keep", "tpl-keep")],
    ))
    runtime.gen_bumps.clear()
    await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-keep")],
        [_scope("s-keep", "tpl-keep")],
    ))
    assert runtime.gen_bumps == ["s-drop"]
    drop_pushes = [p for p in runtime.pool_pushes if p[0] == "s-drop"]
    assert drop_pushes and drop_pushes[-1][2] is None
    assert int(drop_pushes[-1][1]["min_idle_pods"]) == 0
    assert "session_ttl" in drop_pushes[-1][1]

    # 同载荷重放:rm_known 仍含 s-drop(每拍重推 min_idle=0),但不再 bump
    runtime.gen_bumps.clear()
    runtime.pool_pushes.clear()
    await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-keep")],
        [_scope("s-keep", "tpl-keep")],
    ))
    assert runtime.gen_bumps == []
    assert any(p[0] == "s-drop" for p in runtime.pool_pushes)


@requires_lua
async def test_config_sync_b_class_params_no_bump(runtime):
    """B 类纯池参数(session_ttl 等)→ 不 bump(scope/模板定义未动)。"""
    await runtime.seed_template()
    runtime.gen_bumps.clear()
    await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-1", session_ttl=99, pod_ttl=120)],
        [_scope(SCOPE, "tpl-1")],
    ))
    assert runtime.gen_bumps == []
    assert await runtime.rm_state.drain_until(SCOPE) is None


# -------------------------------------------------------------- 锁 / 409 / 红线

@requires_lua
async def test_config_sync_busy_rejects_concurrent(runtime):
    """串行化:锁被占 → 409 CONFIG_SYNC_BUSY。"""
    await runtime.sm_state.redis.set(
        runtime.sm_state.k.lock_config_sync(), "held-by-other", ex=30
    )
    with pytest.raises(ConfigSyncBusy):
        await runtime.config_store.config_sync(
            _payload([_tpl("x")], [_scope("s", "x")])
        )


@requires_lua
async def test_config_sync_rejects_when_sunset_pending(runtime):
    """日落中间态:受影响 scope 有待回收 Pod → 409,且 DB 未被改动(检查先于写库)。

    中间态的判据是**版本**(registered∖candidates 且 deploy_ver ≠ 新版本):
    当前版本的空闲 Pod 属 idle_consider 合法中间态,不得拒绝(回归见
    tests/integration/test_audit_repro.py C1a/C1b)。此处按真实日落残留形态
    构造——软摘除一个版本不匹配的 Pod。
    """
    await runtime.seed_template()
    await runtime.route("sess_1")
    pod_id = (await runtime.sm_state.registered_pods())[0].split(":", 1)[1]
    # 真实日落残留形态:软摘除(ZREM 候选)+ pod:info 记旧版本号
    await runtime.sm_state.redis.zrem(runtime.sm_state.k.scope_pods(SCOPE), pod_id)
    await runtime.sm_state.redis.hset(
        runtime.sm_state.k.pod_info(SCOPE, pod_id), "deploy_ver", "stale-ver-x",
    )
    with pytest.raises(ConfigSyncBusy):
        await runtime.config_store.config_sync(_payload(
            [_tpl("tpl-1", session_ttl=99)],
            [_scope(SCOPE, "tpl-1")],
        ))
    # 拒绝时 DB 未动(旧值仍在)
    assert (await runtime.config_store.get_template("tpl-1")).session_ttl == 60


@requires_lua
async def test_config_sync_a_class_passes_with_current_version_idle_pod(runtime):
    """当前代空闲 Pod(idle_consider 合法中间态)不得阻塞版本变更下发。

    2026-09-15 cyz 实测病理:原判据比**新载荷**版本——版本变更时当前代空闲
    Pod 必然 ≠ 新版,被误判日落遗留;而它 ver==cfg 受 min_idle 底数保护永不
    回收,等它 = 配置面永久 409(暖 Pod idle 33min ≫ pod_ttl=180s 仍 409)。
    修正后基准=当前生效版本 → 放行;老 Pod 落库后被扩散②软摘,reclaim 在
    排空窗口(A 类统一进排空,2026-09-17;session_ttl=1)截止后回收——
    窗口内不收(带会话 Pod 优雅排空),过窗即收(零复用价值不蹲 pod_ttl)。"""
    await runtime.seed_template(min_idle_pods=1, session_ttl=1)
    await runtime.route("sess_1")
    pod_id = (await runtime.sm_state.registered_pods())[0].split(":", 1)[1]
    # 合法中间态:软摘出候选集;版本保持当前值(对照上例,不伪造旧版本号)
    await runtime.sm_state.redis.zrem(runtime.sm_state.k.scope_pods(SCOPE), pod_id)
    result = await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-1", agent_image="agentserver:2.0", session_ttl=1)],
        [_scope(SCOPE, "tpl-1")],
    ))
    assert result["ok"] is True
    # 落库后闭环:扩散②软摘(已在集外)+ reconcile 转 idle
    await runtime.rm_sweeper.reconcile_once()
    # 排空窗口内:不回收(优雅排空)
    await runtime.rm_sweeper.reclaim_once()
    assert pod_id in await runtime.rm_state.all_pod_ids()
    # 过窗(session_ttl=1)→ 回收 + 纪元收尾释放 surge
    await asyncio.sleep(1.2)
    await runtime.rm_sweeper.reclaim_once()
    assert pod_id not in await runtime.rm_state.all_pod_ids()
    assert await runtime.rm_state.drain_until(SCOPE) is None


@requires_lua
def _flaky_write_factory(db_handler, fail_on_write: int):
    """包装 session_factory:第 fail_on_write 次**写语句**(Insert/Update/Delete)
    抛 OperationalError——注入点在事务内部,考验回滚与红线(读语句放行)。"""
    from sqlalchemy import Delete, Insert, Update
    from sqlalchemy.exc import OperationalError

    real_factory = db_handler.session_factory
    state = {"writes": 0}

    def _factory():
        session = real_factory()
        real_execute = session.execute

        async def _execute(*args, **kwargs):
            stmt = args[0] if args else kwargs.get("statement")
            if isinstance(stmt, (Insert, Update, Delete)):
                state["writes"] += 1
                if state["writes"] == fail_on_write:
                    raise OperationalError(
                        "simulated db outage", None, RuntimeError("conn lost"))
            return await real_execute(*args, **kwargs)

        session.execute = _execute
        return session

    return _factory


async def test_db_write_failure_skips_snapshot_and_push(runtime, db_handler, monkeypatch):
    """红线:写 DB 失败 → 事务回滚立即中止,不得 SET 快照、不得推送。"""
    await runtime.seed_template()
    snapshot_before = await runtime.sm_state.routing_snapshot_raw()
    runtime.pool_pushes.clear()

    monkeypatch.setattr(db_handler, "session_factory",
                        _flaky_write_factory(db_handler, fail_on_write=1))
    from sqlalchemy.exc import OperationalError
    with pytest.raises(OperationalError):
        await runtime.config_store.config_sync(_payload(
            [_tpl("tpl-1", session_ttl=200)],
            [_scope(SCOPE, "tpl-1")],
        ))
    assert await runtime.sm_state.routing_snapshot_raw() == snapshot_before
    assert runtime.pool_pushes == []
    template = await runtime.config_store.get_template("tpl-1")
    assert template.session_ttl == 60, "首写已提交(未回滚)才会出现 200"


@requires_lua
async def test_config_sync_db_failure_rolls_back_whole_batch(
        runtime, db_handler, monkeypatch):
    """单事务全有或全无:批量中途失败 → 三表全部回滚(新行不存在、被删行还在),
    移除注入后同载荷重放收敛——重启 ensure_snapshot 无混合态可固化。"""
    await runtime.seed_template()
    runtime.pool_pushes.clear()

    monkeypatch.setattr(db_handler, "session_factory",
                        _flaky_write_factory(db_handler, fail_on_write=2))
    from sqlalchemy.exc import OperationalError
    new_payload = _payload(
        [_tpl("tpl-1"), _tpl("tpl-2", agent_image="agentserver:2.0")],
        [_scope(SCOPE, "tpl-1"), _scope("scope-new", "tpl-2", index=5)],
    )
    with pytest.raises(OperationalError):
        await runtime.config_store.config_sync(new_payload)

    # 半同步 DB 不存在:新模板/新容器/新 scope 全未落,旧 scope 未被删
    assert await runtime.config_store.get_template("tpl-2") is None
    assert set(await runtime.config_store._all_containers()) == {"c-tpl-1"}
    assert {s.scope_id for s in await runtime.config_store.list_scopes()} == {SCOPE}
    assert runtime.pool_pushes == []

    monkeypatch.undo()                           # 移除注入,同载荷重放
    result = await runtime.config_store.config_sync(new_payload)
    assert result["ok"] is True and result["scopes_synced"] == 2
    assert {s.scope_id for s in await runtime.config_store.list_scopes()} == {
        SCOPE, "scope-new"}


@requires_lua
async def test_config_sync_lock_watchdog_renews(
        db_handler, redis_client, sm_state, monkeypatch):
    """锁看门狗:锁内工作超过基线 TTL 时按周期续期维持互斥(期间并发 sync
    409),结束释放;token 为 uuid 形态(同秒时间戳撞 token 误删窗口不存在)。"""
    import asyncio

    from agent_runtime.session_manager import config_store as cs_module
    from agent_runtime.session_manager.config_store import ConfigStore

    pushes: list[str] = []
    delay = {"sec": 0.0}

    async def _push(scope_id, pool, pod_spec):
        pushes.append(scope_id)
        await asyncio.sleep(delay["sec"])

    store = ConfigStore(db_handler, sm_state, push_pool_config=_push,
                        known_rm_scopes=None, bump_generation=None)
    monkeypatch.setattr(cs_module, "CONFIG_SYNC_LOCK_TTL", 2)
    await store.config_sync(_payload([_tpl("tpl-1")], [_scope(SCOPE, "tpl-1")]))

    delay["sec"] = 3.0                           # 锁内工作 3s > 基线 TTL 2s
    lock_key = sm_state.k.lock_config_sync()
    task = asyncio.create_task(store.config_sync(_payload(
        [_tpl("tpl-1", session_ttl=120)], [_scope(SCOPE, "tpl-1")])))
    await asyncio.sleep(2.5)
    assert await redis_client.exists(lock_key) == 1, "看门狗未续期,锁已过期"
    token = (await redis_client.get(lock_key)).decode()
    assert token.startswith("config_sync-") and len(token) > 40   # uuid 形态
    with pytest.raises(ConfigSyncBusy):          # 期间并发 sync 被拒
        await store.config_sync(_payload([_tpl("tpl-x")], [_scope("s-x", "tpl-x")]))
    await task
    assert await redis_client.exists(lock_key) == 0
    assert len(pushes) == 2


# -------------------------------------------------------------- sidecars(多容器)

_SIDECAR = {
    "name": "jiuwenbox",
    "image": "jiuwenbox-amd64:0.0.1",
    "port": 8321,
    "env": {"JIUWENBOX_LISTEN": "tcp://0.0.0.0:8321"},
    "privileged": True,
    "capabilities_add": ["SYS_ADMIN", "NET_ADMIN"],
    "seccomp_unconfined": True,
    "apparmor_unconfined": True,
    "host_path_mounts": [
        {"host_path": "/sys/fs/cgroup", "mount_path": "/sys/fs/cgroup"},
    ],
    "readiness_probe_type": "tcp",
}

# _SIDECAR 经 wire → canonical 的期望形态(所有缺省键填满)
_SIDECAR_CANONICAL = {
    "name": "jiuwenbox",
    "image": "jiuwenbox-amd64:0.0.1",
    "image_pull_policy": "IfNotPresent",
    "command": None,
    "args": None,
    "ports": [{"name": None, "container_port": 8321}],
    "env": {"JIUWENBOX_LISTEN": "tcp://0.0.0.0:8321"},
    "env_from": None,
    "resources": {"cpu_request": None, "memory_request": None,
                  "cpu_limit": None, "memory_limit": None},
    "security_context": {"run_as_user": None, "run_as_group": None,
                         "privileged": True,
                         "capabilities_add": ["NET_ADMIN", "SYS_ADMIN"],
                         "capabilities_drop": [],
                         "seccomp_unconfined": True,
                         "apparmor_unconfined": True},
    "host_path_mounts": [{"host_path": "/sys/fs/cgroup",
                          "mount_path": "/sys/fs/cgroup",
                          "read_only": False, "host_path_type": None}],
    "configmap_mounts": [], "pvc_mounts": [], "nfs_mounts": [],
    "empty_dir_mounts": [], "secret_mounts": [], "csi_mounts": [],
    "readiness_probe": {"probe_type": "tcp", "path": "/health",
                        "initial_delay": 5, "period": 10, "timeout": 3,
                        "command": None},
    "restart_policy": None,
}


@requires_lua
async def test_config_sync_persists_and_roundtrips_sidecars(runtime):
    """sidecars 下发 → DB(JSON 列) → get_template 回读 = 规范形(默认键填满)。"""
    await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-box", sidecars=[_SIDECAR])],
        [_scope(SCOPE, "tpl-box")],
    ))
    t = await runtime.config_store.get_template("tpl-box")
    assert t.sidecars == [_SIDECAR_CANONICAL]
    # deploy_subset 携带 sidecars;json 可序列化(RM 缓存 pod_spec_json 用)
    subset = t.deploy_subset()
    import json
    assert subset["sidecars"] == t.sidecars
    assert json.loads(json.dumps(subset))["sidecars"][0]["name"] == "jiuwenbox"
    # pool 推送同样携带
    assert runtime.pool_pushes and runtime.pool_pushes[-1][2] is not None
    assert runtime.pool_pushes[-1][2]["sidecars"] == t.sidecars


@requires_lua
async def test_config_sync_rejects_invalid_sidecars_without_side_effect(runtime):
    """坏 sidecar 容器(拼错键)→ InvalidParams 400;锁外校验零副作用(DB 无行)。"""
    with pytest.raises(InvalidParams, match="unknown keys"):
        await runtime.config_store.config_sync({
            "containers": [
                _main_container(),
                {"container_id": "c-bad-sc", "name": "box", "image": "x:1",
                 "securityContext": {"capabilitesAdd": ["SYS_ADMIN"]}},  # 拼错键
            ],
            "templates": [_split_tpl("tpl-bad", sidecars=["c-bad-sc"])],
            "scopes": [_scope(SCOPE, "tpl-bad")],
        })
    assert await runtime.config_store.get_template("tpl-bad") is None


# ---------------------------------------------- node_name / run_as_user / run_as_group

@requires_lua
async def test_config_sync_persists_and_roundtrips_pod_placing_fields(runtime):
    """nodeName/runAsUser/runAsGroup 下发 → DB → get_template 回读;
    deploy_subset 携带(进 deploy_ver 指纹,A 类)。wire 为 K8s 严格 int
    (数字串不再容忍——legacy 内联时代的 _INT_FIELDS 宽容随收紧移除)。"""
    await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-pin", node_name="ecs-38b3-0001",
              run_as_user=1000, run_as_group=1000)],
        [_scope(SCOPE, "tpl-pin")],
    ))
    t = await runtime.config_store.get_template("tpl-pin")
    secctx = t.main_container["security_context"]
    assert (t.node_name, secctx["run_as_user"],
            secctx["run_as_group"]) == ("ecs-38b3-0001", 1000, 1000)
    subset = t.deploy_subset()
    assert subset["node_name"] == "ecs-38b3-0001"
    assert subset["main_container"]["security_context"]["run_as_user"] == 1000


@requires_lua
async def test_config_sync_rejects_malformed_pod_placing_fields(runtime):
    """run_as_user 畸形(bool/非数字串/负值)与坏 node_name → 400,零副作用。"""
    for field, bad, match in (
            ("run_as_user", True, "must be an integer"),
            ("run_as_user", "abc", "must be an integer"),
            ("run_as_user", -1, "must be an integer"),
            ("run_as_group", -2, "must be an integer"),
            ("node_name", "bad node", "must be a hostname"),
            ("node_name", "a" * 254, "must be a hostname"),
            ("node_name", 123, "must be a hostname"),
    ):
        with pytest.raises(InvalidParams, match=match):
            await runtime.config_store.config_sync(_payload(
                [_tpl("tpl-bad", **{field: bad})],
                [_scope(SCOPE, "tpl-bad")],
            ))
        assert await runtime.config_store.get_template("tpl-bad") is None


@requires_lua
async def test_config_sync_node_name_empty_string_is_unset(runtime):
    """node_name 空串与未设同义(归一 None;渲染侧 or None,指纹不漂移)。"""
    await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-plain", node_name="")],
        [_scope(SCOPE, "tpl-plain")],
    ))
    t = await runtime.config_store.get_template("tpl-plain")
    assert t.node_name is None
    assert t.deploy_subset()["node_name"] is None


@requires_lua
async def test_config_sync_pod_placing_fields_are_a_class(runtime):
    """三字段变更 → deploy_ver 变化(A 类日落判据);未设时 None 不进指纹
    (存量模板 deploy_ver 不因升级漂移)。"""
    await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-a", node_name="node-1")],
        [_scope(SCOPE, "tpl-a")],
    ))
    before = (await runtime.config_store.get_template("tpl-a")).deploy_ver()
    # 未设字段的两模板:与历史指纹一致(None 被 fingerprint 滤除)
    await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-a", node_name="node-2")],     # 换节点 = A 类变更
        [_scope(SCOPE, "tpl-a")],
    ))
    after = (await runtime.config_store.get_template("tpl-a")).deploy_ver()
    assert before != after


@requires_lua
async def test_config_sync_sidecars_change_triggers_a_class_sunset(runtime):
    """sidecar 变更(镜像升级)是 A 类:软摘除老 Pod + 新 route 扩新版本。"""
    await runtime.seed_template(sidecars=[_SIDECAR])
    await runtime.route("sess_1")
    assert await runtime.sm_state.scope_pod_ids(SCOPE)

    runtime.pool_pushes.clear()
    await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-1", sidecars=[dict(_SIDECAR, image="jiuwenbox-amd64:0.0.2")])],
        [_scope(SCOPE, "tpl-1")],
    ))
    assert await runtime.sm_state.scope_pod_ids(SCOPE) == []  # 软摘除
    cfg = await runtime.rm_state.load_scope_config(SCOPE)
    assert cfg.get("deploy_ver")
    result = await runtime.route("sess_2")
    assert await runtime.sm_state.pod_deploy_ver(SCOPE, result["pod_id"]) == \
        cfg["deploy_ver"]
    # FakeK8s 收到的新 pod_spec 带新 sidecar 镜像
    assert runtime.k8s.deployed_specs[-1]["sidecars"][0]["image"] == \
        "jiuwenbox-amd64:0.0.2"


@requires_lua
async def test_config_sync_sidecars_removal_triggers_a_class_sunset(runtime):
    """有 → 无(去掉 sidecars)同样 A 类日落(指纹回退到无 sidecar 形态)。"""
    await runtime.seed_template(sidecars=[_SIDECAR])
    await runtime.route("sess_1")
    assert await runtime.sm_state.scope_pod_ids(SCOPE)

    await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-1")],
        [_scope(SCOPE, "tpl-1")],
    ))
    assert await runtime.sm_state.scope_pod_ids(SCOPE) == []  # 软摘除
    result = await runtime.route("sess_2")
    assert runtime.k8s.deployed_specs[-1]["sidecars"] is None


def test_template_from_row_rejects_legacy_inline_rows():
    """无 main_container_id 的行不再水合 → None(fail-closed)。

    wire 已三段式独占;缺引用 = 未收敛残骸,重放 config_sync 收敛。
    """
    from types import SimpleNamespace

    from agent_runtime.session_manager.config_store import (
        _COLUMN_OF,
        INIT_SIDECAR_CONTAINER_IDS_COLUMN,
        template_from_row,
    )

    base = {column: None for column in _COLUMN_OF.values()}
    base.update(template_id="tpl-legacy")
    # 无 main_container_id → fail-closed(不依赖已删的 legacy 内联列)
    assert template_from_row(SimpleNamespace(**base)) is None


def test_template_from_row_rejects_out_of_bound_init_refs():
    """手改 DB 的越界 init 列(容器存在但未登记为 sidecar)→ fail-closed。"""
    from types import SimpleNamespace

    from agent_runtime.session_manager.config_store import (
        _COLUMN_OF,
        INIT_SIDECAR_CONTAINER_IDS_COLUMN,
        template_from_row,
    )
    from agent_runtime.session_manager.container_spec import parse_container_spec

    base = {column: None for column in _COLUMN_OF.values()}
    base.update(
        template_id="tpl-init",
        main_container_id="c-main-1",
        sidecar_container_ids=["c-side-1"],
    )
    # init 标记存预留列 reserve5（列名认领见 config_store.py）
    base[INIT_SIDECAR_CONTAINER_IDS_COLUMN] = ["c-side-2"]
    containers = {
        "c-main-1": parse_container_spec(
            {"container_id": "c-main-1", "image": "i:1"}, "c", role="main"),
        "c-side-1": parse_container_spec(
            {"container_id": "c-side-1", "name": "box", "image": "i:1"},
            "c", role="sidecar"),
        "c-side-2": parse_container_spec(
            {"container_id": "c-side-2", "name": "ghost", "image": "i:1"},
            "c", role="sidecar"),
    }
    assert template_from_row(
        SimpleNamespace(**base), containers) is None


def test_template_from_row_skips_corrupt_container_sections():
    """split 行 + 容器段落坏值(手改 DB)→ 水合校验失败 → None(fail-closed)。"""
    from types import SimpleNamespace

    from agent_runtime.session_manager.config_store import (
        _COLUMN_OF,
        template_from_row,
    )
    from agent_runtime.session_manager.container_spec import parse_container_spec

    base = {column: None for column in _COLUMN_OF.values()}
    base.update(template_id="tpl-x", main_container_id="c-main-1")
    row = SimpleNamespace(**base)
    spec = parse_container_spec(
        {"container_id": "c-main-1", "image": "i:1"}, "c", role="main")
    # 挂载引用不存在的卷 → canonical 校验拒 → 整模板跳过
    bad = dict(spec, volume_mounts=[{"name": "ghost", "mount_path": "/g"}])
    assert template_from_row(row, {"c-main-1": bad}) is None
    # 干净容器(无挂载)→ 水合成功
    out = template_from_row(row, {"c-main-1": dict(spec)})
    assert out is not None and out.main_container["host_path_mounts"] == []


@requires_lua
async def test_route_and_pool_push_carry_sidecars_end_to_end(runtime):
    """端到端:seed(sidecars) → route → FakeK8s 收到的 pod_spec 含规范形 sidecars。"""
    await runtime.seed_template(sidecars=[_SIDECAR])
    result = await runtime.route("sess-e2e")
    assert result["pod_id"]

    # FakeK8s 录制:deploy 真正收到 canonical sidecars
    assert runtime.k8s.deployed_specs, "FakeK8s.deployed_specs 未录制"
    assert runtime.k8s.deployed_specs[0]["sidecars"] == [_SIDECAR_CANONICAL]
    # RM scope:config 缓存的 pod_spec_json 同样携带
    cfg = await runtime.rm_state.load_scope_config(SCOPE)
    import json
    cached = json.loads(cfg["pod_spec_json"])
    assert cached["sidecars"] == [_SIDECAR_CANONICAL]


@requires_lua
async def test_config_sync_roundtrips_agent_and_sidecar_mounts(runtime):
    """主容器三种挂载 + sidecar cm/pvc 下发 → DB JSON 列回读 = 规范形。"""
    await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-mnt",
              agent_host_path_mounts=[{"host_path": "/host/c", "mount_path": "/etc/host"}],
              agent_configmap_mounts=[{"config_map_name": "agent-cm",
                                       "mount_path": "/etc/agent/config.yaml",
                                       "sub_path": "config.yaml"}],
              agent_pvc_mounts=[{"claim_name": "agent-data", "mount_path": "/data"}],
              sidecars=[dict(_SIDECAR,
                             configmap_mounts=[{"config_map_name": "box-policy",
                                                "mount_path": "/etc/box/policy.yaml",
                                                "sub_path": "policy.yaml"}])])],
        [_scope(SCOPE, "tpl-mnt")],
    ))
    t = await runtime.config_store.get_template("tpl-mnt")
    main = t.main_container
    assert main["host_path_mounts"] == [
        {"host_path": "/host/c", "mount_path": "/etc/host",
         "read_only": False, "host_path_type": None}]
    assert main["configmap_mounts"][0]["sub_path"] == "config.yaml"
    assert main["configmap_mounts"][0]["read_only"] is True
    assert main["pvc_mounts"] == [{"claim_name": "agent-data",
                                   "mount_path": "/data", "read_only": False}]
    assert t.sidecars[0]["configmap_mounts"][0]["config_map_name"] == "box-policy"
    # deploy_subset 携带 canonical 容器段,整体 json 可序列化
    subset = t.deploy_subset()
    import json
    json.loads(json.dumps(subset))
    assert subset["main_container"]["pvc_mounts"] == main["pvc_mounts"]


@requires_lua
async def test_config_sync_agent_mount_change_is_a_class(runtime):
    """主容器挂载变更(A 类):软摘除老 Pod(挂载烘焙进 Pod,同 sidecars 语义)。"""
    await runtime.seed_template(agent_configmap_mounts=[
        {"config_map_name": "cm-1", "mount_path": "/cfg"}])
    await runtime.route("sess_1")
    assert await runtime.sm_state.scope_pod_ids(SCOPE)
    await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-1", agent_configmap_mounts=[
            {"config_map_name": "cm-2", "mount_path": "/cfg"}])],
        [_scope(SCOPE, "tpl-1")],
    ))
    assert await runtime.sm_state.scope_pod_ids(SCOPE) == []


# -------------------------------------------------------------- 三段式契约(容器表拆分)

def _main_container(container_id="c-main-1", **overrides) -> dict:
    return {"container_id": container_id, "name": "agent",
            "image": "agentserver:1.0",
            "ports": [{"name": "sse", "containerPort": 8086}],
            "imagePullPolicy": "IfNotPresent", **overrides}


def _split_tpl(template_id, main_cid="c-main-1", sidecars=None, **overrides):
    return {"template_id": template_id, "main_container_id": main_cid,
            "sidecar_container_ids": sidecars or [],
            "namespace": "default", **overrides}


def _split_payload(containers, templates, scopes=None):
    return {"containers": containers, "templates": templates,
            "scopes": scopes if scopes is not None else [
                {"scope_id": "scope-main", "index": 0,
                 "template_id": templates[0]["template_id"],
                 "routing_rules": ""}]}


@requires_lua
async def test_split_contract_deploy_ver_identical_to_inline(runtime):
    """★承重:三段式水合 Template == 逐字段等价的内联构造 → deploy_ver/快照
    JSON 逐字节相等。内联腿改为直接构造 Template(wire 层已收紧,legacy
    载荷不可再下发;双路径等价性在 2026-08-31 收紧前经实测锁定)。"""
    from agent_runtime.session_manager.models import Template
    from agent_runtime.session_manager.routing import template_to_json

    # 三段式下发(含 sidecar + env + 资源 + 探针 + 挂载)
    containers = [
        _main_container(
            env=[{"name": "K", "value": "v"}],
            resources={"requests": {"cpu": "500m"}},
            securityContext={"runAsUser": 1000},
            readinessProbe={"httpGet": {"path": "/api/v1/health"},
                            "periodSeconds": 7},
            volumeMounts=[{"name": "cfg", "mountPath": "/etc/agent"}]),
        {"container_id": "c-box-1", "name": "jiuwenbox", "image": "box:1",
         "ports": [{"containerPort": 8321}], "securityContext": {"privileged": True},
         "volumeMounts": [{"name": "hp", "mountPath": "/m"}]},
    ]
    templates = [_split_tpl(
        "tpl-x", sidecars=["c-box-1"],
        volumes=[{"name": "cfg", "configMap": {"name": "agent-cm"}},
                 {"name": "hp", "hostPath": {"path": "/h"}}])]
    await runtime.config_store.config_sync(
        _split_payload(containers, templates))
    split_template = await runtime.config_store.get_template("tpl-x")
    assert split_template is not None

    # 逐字段等价的手构 canonical Template(等值基准;__post_init__ 归一到
    # 与三段式水合同一 canonical → deploy_ver/快照 JSON 逐字节相等)
    inline_template = Template(
        template_id="tpl-x",
        main_container={
            "name": "agent", "image": "agentserver:1.0",
            "ports": [{"name": "sse", "container_port": 8086}],
            "env": {"K": "v"},
            "resources": {"cpu_request": "500m"},
            "security_context": {"run_as_user": 1000},
            "readiness_probe": {"probe_type": "http",
                                "path": "/api/v1/health", "period": 7},
            "configmap_mounts": [{"config_map_name": "agent-cm",
                                  "mount_path": "/etc/agent"}],
        },
        sidecars=[{
            "name": "jiuwenbox", "image": "box:1",
            "ports": [{"name": None, "container_port": 8321}],
            "security_context": {"privileged": True},
            "host_path_mounts": [{"host_path": "/h", "mount_path": "/m"}],
        }],
    )
    assert split_template.deploy_ver() == inline_template.deploy_ver()
    assert template_to_json(split_template) == template_to_json(inline_template)


@requires_lua
async def test_split_sync_persists_rows_and_routes(runtime):
    """三段式落库:模板行只持引用与 volumes,容器行齐;route 正常出 sse_url。"""
    result = await runtime.config_store.config_sync(_split_payload(
        [_main_container()], [_split_tpl("tpl-s")]))
    assert result["containers_synced"] == 1
    assert result["containers_deleted"] == 0

    from agent_runtime.session_manager.config_store import (
        CONTAINER_TABLE, TEMPLATE_TABLE)
    row = await runtime.db.get(TEMPLATE_TABLE, {"template_id": "tpl-s"})
    assert row.main_container_id == "c-main-1"
    assert row.sidecar_container_ids is None          # 空列表归一 None
    assert row.volumes is None
    crow = await runtime.db.get(CONTAINER_TABLE, {"container_id": "c-main-1"})
    assert crow is not None and crow.image == "agentserver:1.0"

    outcome = await runtime.route("s1")
    assert outcome["pod_sse_url"].startswith("http://")


@requires_lua
async def test_secret_volume_sync_database_and_route(runtime):
    """Secret 名称/key 经过 config_sync、DB 回读、route 后完整到达 RM。"""
    from agent_runtime.session_manager.config_store import TEMPLATE_TABLE
    payload = _split_payload([_main_container(
        env=[{"name": "SSL_CERT_FILE", "value": "/etc/ca/ca.pem"}],
        volumeMounts=[{"name": "ca", "mountPath": "/etc/ca"}])],
        [_split_tpl("tpl-secret", volumes=[{"name": "ca", "secret": {
            "secretName": "shared-ca", "items": [{"key": "root.pem", "path": "ca.pem"}]}}])])
    await runtime.config_store.config_sync(payload)
    row = await runtime.db.get(TEMPLATE_TABLE, {"template_id": "tpl-secret"})
    assert row.volumes[0]["secret_name"] == "shared-ca"
    template = await runtime.config_store.get_template("tpl-secret")
    await runtime.route("secret-session")
    spec = runtime.k8s.deployed_specs[0]
    assert spec["main_container"]["secret_mounts"] == template.main_container["secret_mounts"]
    assert spec["main_container"]["secret_mounts"][0]["read_only"] is True
    assert spec["main_container"]["env"]["SSL_CERT_FILE"] == "/etc/ca/ca.pem"


@requires_lua
async def test_container_image_change_updates_deploy_ver(runtime):
    """容器镜像变更 → A 类(deploy_ver 变化 + 新 pod_spec 推送)。"""
    await runtime.config_store.config_sync(_split_payload(
        [_main_container()], [_split_tpl("tpl-a")]))
    old = await runtime.config_store.get_template("tpl-a")
    await runtime.config_store.config_sync(_split_payload(
        [_main_container(image="agentserver:2.0")], [_split_tpl("tpl-a")]))
    new = await runtime.config_store.get_template("tpl-a")
    assert new.deploy_ver() != old.deploy_ver()
    assert new.agent_image == "agentserver:2.0"
    # 最后一拍推送带新 pod_spec(RM 侧 pod_spec_json/deploy_ver 收敛)
    scope_id, pool, pod_spec = runtime.pool_pushes[-1]
    assert pod_spec["main_container"]["image"] == "agentserver:2.0"


@requires_lua
async def test_container_gc_removes_unreferenced_rows(runtime):
    """全量替换语义:本批未出现的容器行被删(containers_deleted 计数)。"""
    from agent_runtime.session_manager.config_store import CONTAINER_TABLE

    containers = [_main_container(), _main_container("c-unused")]
    # c-unused 未被引用 → 整个 payload 400(零副作用)
    with pytest.raises(InvalidParams, match=r"not referenced"):
        await runtime.config_store.config_sync(_split_payload(
            containers, [_split_tpl("tpl-g")]))

    containers = [_main_container(),
                  {"container_id": "c-box-9", "name": "box9", "image": "b:1"}]
    await runtime.config_store.config_sync(_split_payload(
        containers, [_split_tpl("tpl-g", sidecars=["c-box-9"])]))
    # 再下发去掉 sidecar 引用 → c-box-9 被 GC
    result = await runtime.config_store.config_sync(_split_payload(
        [_main_container()], [_split_tpl("tpl-g")]))
    assert result["containers_deleted"] == 1
    assert await runtime.db.get(
        CONTAINER_TABLE, {"container_id": "c-box-9"}) is None


@requires_lua
async def test_container_shared_across_templates(runtime):
    """同容器 + 同卷被多模板引用:各 hydration 正确,行唯一。"""
    containers = [
        _main_container(volumeMounts=[{"name": "hp", "mountPath": "/m"}]),
        {"container_id": "c-s", "name": "sharer", "image": "s:1"},
    ]
    volumes = [{"name": "hp", "hostPath": {"path": "/h"}}]
    templates = [
        _split_tpl("tpl-1", sidecars=["c-s"], volumes=volumes),
        _split_tpl("tpl-2", main_cid="c-main-1", sidecars=["c-s"],
                   volumes=volumes),
    ]
    await runtime.config_store.config_sync(_split_payload(containers, templates))
    for tid in ("tpl-1", "tpl-2"):
        t = await runtime.config_store.get_template(tid)
        assert t is not None
        assert t.main_container["host_path_mounts"] == [
            {"host_path": "/h", "mount_path": "/m", "read_only": False,
             "host_path_type": None}]
        assert [sc["name"] for sc in t.sidecars] == ["sharer"]


@requires_lua
async def test_split_form_rejections_zero_side_effect(runtime):
    """legacy 载荷/mixed/悬挂引用/双角色/缺引用键 → 400 且 DB/快照零变化。"""
    from agent_runtime.session_manager.config_store import CONTAINER_TABLE

    await runtime.seed_template("tpl-base", scope_id="scope-main")
    snapshot_before = await runtime.redis.get(
        runtime.sm_state.k.routing_snapshot())
    templates_before = await runtime.db.list_records(
        "service_config_template", limit=100)
    containers_before = await runtime.db.list_records(CONTAINER_TABLE, limit=100)

    # legacy 内联载荷(wire 独占收紧后拒绝;空载荷同样要求三键)
    with pytest.raises(InvalidParams, match=r"three-part contract"):
        await runtime.config_store.config_sync(
            {"templates": [_tpl("tpl-m")], "scopes": [_scope(SCOPE, "tpl-m")]})
    with pytest.raises(InvalidParams, match=r"three-part contract"):
        await runtime.config_store.config_sync(
            {"templates": [], "scopes": []})
    with pytest.raises(InvalidParams, match=r"mixes container references"):
        await runtime.config_store.config_sync(_split_payload(
            [_main_container()],
            [{"template_id": "tpl-m", "main_container_id": "c-main-1",
              "agent_image": "leak:1"}]))
    with pytest.raises(InvalidParams, match=r"not present in the payload"):
        await runtime.config_store.config_sync(_split_payload(
            [], [_split_tpl("tpl-m", main_cid="c-ghost")]))
    with pytest.raises(InvalidParams, match=r"both main and sidecar"):
        await runtime.config_store.config_sync(_split_payload(
            [_main_container()],
            [_split_tpl("tpl-m", sidecars=["c-main-1"])]))
    # containers 段在但模板缺 main_container_id → 400
    with pytest.raises(InvalidParams, match=r"requires a non-empty main_container_id"):
        await runtime.config_store.config_sync({
            "containers": [_main_container()],
            "templates": [_tpl("tpl-m")],
            "scopes": [_scope(SCOPE, "tpl-m")]})

    assert await runtime.redis.get(
        runtime.sm_state.k.routing_snapshot()) == snapshot_before
    after = await runtime.db.list_records(
        "service_config_template", limit=100)
    assert len(after) == len(templates_before)
    containers_after = await runtime.db.list_records(CONTAINER_TABLE, limit=100)
    assert {c.container_id for c in containers_after} \
        == {c.container_id for c in containers_before}


@requires_lua
async def test_new_form_row_with_missing_container_skipped(runtime):
    """引用损坏(容器行缺失)→ 整模板跳过,get_template None,引用 scope 不命中。"""
    from agent_runtime.session_manager.config_store import (
        ROUTING_SCOPE_TABLE, TEMPLATE_TABLE)

    await runtime.seed_template("tpl-ok", scope_id="scope-ok")
    # 直插一条引用幽灵容器的新形态行(手删 DB/GC 误删形态)+ 指向它的 scope
    await runtime.db.create(TEMPLATE_TABLE, {
        "template_id": "tpl-ghost", "cluster_id": "",
        "template_name": "", "namespace": "default",
        "pod_name": "agentserver", "sse_path": "/sse",
        "ready_timeout": 300, "ready_poll_interval": 2,
        "scope_concurrency": 3, "pod_concurrency": 2,
        "pod_ttl": 300, "session_ttl": 60, "min_idle_pods": 0,
        "main_container_id": "c-missing", "sidecar_container_ids": None,
        "volumes": None,
        "created_at": datetime.utcnow(), "updated_at": datetime.utcnow(),
    })
    await runtime.db.create(ROUTING_SCOPE_TABLE, {
        "cluster_id": "", "scope_id": "scope-ghost", "match_index": -1,
        "template_id": "tpl-ghost", "routing_rules": "user_id in ('ghost-u')",
        "created_at": datetime.utcnow(), "updated_at": datetime.utcnow(),
    })
    await runtime.config_store.rebuild_snapshot()
    assert await runtime.config_store.get_template("tpl-ghost") is None
    # 指向幽灵模板的 scope 被跳过 → 落到通配兜底(tpl-ok 正常)。
    # 若坏模板未被跳过,快照携带空镜像模板会路由出不可部署的 Pod。
    _, template = await runtime.config_store.resolve("ghost-u", "g", "b")
    assert template.template_id == "tpl-ok"


@requires_lua
@requires_lua
async def test_legacy_payload_rejected_after_split_rows(runtime):
    """wire 独占:legacy 内联载荷 → 400,已落库的新形态行原样保留。"""
    from agent_runtime.session_manager.config_store import CONTAINER_TABLE

    await runtime.config_store.config_sync(_split_payload(
        [_main_container()], [_split_tpl("tpl-d")]))
    assert await runtime.db.get(
        CONTAINER_TABLE, {"container_id": "c-main-1"}) is not None

    with pytest.raises(InvalidParams, match=r"three-part contract"):
        await runtime.config_store.config_sync(
            {"templates": [_tpl("tpl-d", agent_image="agentserver:9.9")],
             "scopes": [_scope(SCOPE, "tpl-d")]})
    # 拒绝零副作用:容器行与模板行都未被改动
    assert await runtime.db.get(
        CONTAINER_TABLE, {"container_id": "c-main-1"}) is not None
    t = await runtime.config_store.get_template("tpl-d")
    assert t is not None and t.agent_image == "agentserver:1.0"


@requires_lua
async def test_split_template_node_name_wire_alias(runtime):
    """nodeName(K8s 拼写)→ node_name 生效;snake 双形态 → 400(防静默二义)。

    2026-08-31 真实踩点:运维脚本切三段式时 nodeName 被静默丢弃、节点绑定
    失效——K8s 拼写键必须有显式翻译与测试。
    """
    await runtime.config_store.config_sync(_split_payload(
        [_main_container()], [_split_tpl("tpl-nn", nodeName="arm-master")]))
    t = await runtime.config_store.get_template("tpl-nn")
    assert t is not None and t.node_name == "arm-master"
    with pytest.raises(InvalidParams, match=r"k8s wire spelling"):
        await runtime.config_store.config_sync(_split_payload(
            [_main_container()], [_split_tpl("tpl-nn2", node_name="arm-master")]))


# -------------------------------------------------------------- config_refresh(场景 M-R)

@requires_lua
async def test_config_refresh_sunsets_candidates_and_bumps_generation(runtime):
    """强制刷新:全 scope 候选集清空 + RM 代次 +1;配置零变化。"""
    await runtime.seed_template(agent_image="agentserver:1.0")
    await runtime.route("sess_1")
    assert await runtime.sm_state.scope_pod_ids(SCOPE)

    result = await runtime.config_store.config_refresh()
    assert result["ok"] is True
    assert result["scopes_refreshed"] == 1
    assert result["pods_sunset"] == 1
    assert result["generations"] == {SCOPE: 1}
    assert runtime.gen_bumps == [SCOPE]
    # 候选集软摘除;RM config 代次落地
    assert await runtime.sm_state.scope_pod_ids(SCOPE) == []
    cfg = await runtime.rm_state.load_scope_config(SCOPE)
    assert cfg.get("generation") == "1"
    # 配置本身未动(deploy_ver 与 seed 时一致)
    old_cfg = await runtime.rm_state.load_scope_config(SCOPE)
    assert old_cfg.get("deploy_ver")
    t = await runtime.config_store.get_template("tpl-1")
    assert t is not None and t.agent_image == "agentserver:1.0"


@requires_lua
async def test_config_refresh_rejects_when_sunset_pending(runtime):
    """refresh 串行闸门:上一轮 refresh 日落的老代 Pod 未回收 → 409,零副作用。

    判据是**代次**(registered Pod generation ≠ scope 当前代次)——refresh 不改
    deploy_ver,config_sync 的版本判定守卫对这些 Pod 失明(钉死语义见
    test_config_sync_not_blocked_by_refresh_sunset_pods),故 refresh 必须按
    generation 自查。回收后放行的完整生命周期见 test_force_refresh.py R5;
    病理实录:2026-09-11 wangchang 环境 9 分钟 4 连刷,多代日落堆积蹲占
    max_pods=2 把滚动窗口焊死 2.5 分钟。
    """
    await runtime.seed_template()
    await runtime.route("sess_1")
    r1 = await runtime.config_store.config_refresh()      # gen 1:老 Pod(gen "")日落
    assert r1["generations"] == {SCOPE: 1}

    with pytest.raises(ConfigSyncBusy, match="pending reclaim"):
        await runtime.config_store.config_refresh()       # 老 Pod 未回收 → 409

    # 拒绝时零副作用:代次未再 bump、候选集维持日落后的空、锁未遗留
    assert runtime.gen_bumps == [SCOPE]
    assert await runtime.sm_state.scope_pod_ids(SCOPE) == []
    assert await runtime.sm_state.redis.exists(
        runtime.sm_state.k.lock_config_sync()) == 0
    cfg = await runtime.rm_state.load_scope_config(SCOPE)
    assert cfg.get("generation") == "1"


@requires_lua
async def test_config_refresh_preserves_session_affinity(runtime):
    """刷新后存量会话亲和不变:同 session route 回同 Pod、touch 仍 True。"""
    await runtime.seed_template()
    first = await runtime.route("sess_1")
    await runtime.config_store.config_refresh()
    # 亲和续期直读 session HASH,不查候选集 → 老 Pod 继续服务存量会话
    again = await runtime.route("sess_1")
    assert again["pod_id"] == first["pod_id"]
    assert await runtime.orchestrator.touch("sess_1") is True


@requires_lua
async def test_config_refresh_rejects_payload(runtime):
    """无载荷契约:rawdata 非空 → 400 VALIDATION,且零副作用。"""
    await runtime.seed_template()
    with pytest.raises(InvalidParams, match=r"takes no payload"):
        await runtime.config_store.config_refresh({"templates": []})
    # 零副作用:锁未被遗留、代次未动
    assert runtime.gen_bumps == []
    assert await runtime.sm_state.redis.exists(
        runtime.sm_state.k.lock_config_sync()) == 0
    cfg = await runtime.rm_state.load_scope_config(SCOPE)
    assert cfg.get("generation") is None


@requires_lua
async def test_config_refresh_busy_conflicts_with_config_sync_lock(runtime):
    """与 config_sync 共用锁:锁被占 → 双向 409 CONFIG_SYNC_BUSY。"""
    await runtime.seed_template()
    await runtime.sm_state.redis.set(
        runtime.sm_state.k.lock_config_sync(), "held-by-other", ex=30
    )
    with pytest.raises(ConfigSyncBusy):
        await runtime.config_store.config_refresh()


@requires_lua
async def test_config_refresh_empty_db_is_noop(runtime):
    """无 scope → 空 noop 响应(不 bump 不摘除)。"""
    result = await runtime.config_store.config_refresh()
    assert result == {"ok": True, "scopes_refreshed": 0,
                      "pods_sunset": 0, "generations": {}}
    assert runtime.gen_bumps == []


@requires_lua
async def test_config_refresh_touches_neither_db_nor_snapshot(runtime):
    """刷新不写 DB 不动快照;重推池参数(值与 seed 相同,带 pod_spec)。"""
    await runtime.seed_template()
    await runtime.route("sess_1")
    snapshot_before = await runtime.sm_state.routing_snapshot_raw()
    templates_before = await runtime.config_store.list_templates()
    scopes_before = await runtime.config_store.list_scopes()

    runtime.pool_pushes.clear()
    await runtime.config_store.config_refresh()

    assert await runtime.sm_state.routing_snapshot_raw() == snapshot_before
    assert await runtime.config_store.list_templates() == templates_before
    assert await runtime.config_store.list_scopes() == scopes_before
    # 重推带 pod_spec(RM 缓存就绪,autoscale 可按存量 spec 重建)
    assert runtime.pool_pushes and runtime.pool_pushes[-1][0] == SCOPE
    assert runtime.pool_pushes[-1][2] is not None


@requires_lua
async def test_config_refresh_skips_scope_with_missing_template(runtime, caplog):
    """悬挂引用 scope(模板行被直删)→ 跳过不刷,WARNING 留痕。"""
    import logging as _logging

    await runtime.seed_template()
    # 直删模板行造悬挂引用(写路径造不出来;模板缺失时 list 水合返回 None)
    await runtime.db.delete(
        "service_config_template", {"template_id": "tpl-1"})
    with caplog.at_level(_logging.WARNING,
                         logger="agent_runtime.session_manager"):
        result = await runtime.config_store.config_refresh()
    assert result["scopes_refreshed"] == 0
    assert SCOPE not in result["generations"]
    assert runtime.gen_bumps == []
    assert any("template missing" in r.getMessage() for r in caplog.records)


@requires_lua
async def test_config_sync_not_blocked_by_refresh_sunset_pods(runtime):
    """守卫语义钉死:config_refresh 的老代 Pod(版本相同、候选集外)对
    config_sync 日落中间态守卫不可见 → 后续同版本/B 类下发不 409。

    老代 Pod 回收由 reclaim 的代次感知保证(见 test_force_refresh.py R1),
    配置面不得因刷新残留长时间 409(同 C1a/C1b 病理)。
    """
    await runtime.seed_template(agent_image="agentserver:1.0")
    await runtime.route("sess_1")
    await runtime.config_store.config_refresh()
    # 刷新残留:registered∖candidates 的老代 Pod,版本与当前配置一致
    registered = await runtime.sm_state.registered_pods()
    assert registered   # 老 Pod 仍在(会话还活着)
    # B 类下发(同 deploy_ver)不被阻塞
    result = await runtime.config_store.config_sync(_payload(
        [_tpl("tpl-1", agent_image="agentserver:1.0", session_ttl=99)],
        [_scope(SCOPE, "tpl-1")],
    ))
    assert result["ok"] is True


@requires_lua
async def test_rebuild_snapshot_logs_template_params(runtime, caplog):
    """生效参数留痕:快照重建每模板一行 sc/pc/min_idle/ttl/派生 max_pods。

    对账用:「配置页 vs 运行时实际生效值」只看这行(2026-09-08 wangchang
    环境排障:pc 生效值与配置认知不符,只能从 max_followers=pc-1 间接反推)。
    """
    import logging

    await runtime.seed_template(
        scope_concurrency=7, pod_concurrency=3, min_idle_pods=1)
    caplog.clear()                       # seed 的 config_sync 也走快照重建
    with caplog.at_level(logging.INFO,
                         logger="agent_runtime.session_manager"):
        await runtime.config_store.ensure_snapshot()
    lines = [r.getMessage() for r in caplog.records
             if "snapshot template" in r.getMessage()]
    assert len(lines) == 1
    assert "sc=7" in lines[0] and "pc=3" in lines[0]
    assert "min_idle=1" in lines[0] and "session_ttl=60s" in lines[0]
    assert "max_pods=3" in lines[0]        # ⌈7/3⌉ 派生值同打印


@requires_lua
async def test_template_empty_namespace_roundtrip(runtime):
    """namespace=""(继承语义):sync 接受、往返存活、deploy_subset 原样携带。

    k8s 层 falsy 兜底到 default_namespace——集群内 = POD_NAMESPACE(downward
    API)解析的 runtime 自身 ns;DB 列 NOT NULL 允许空串,契约/库零改动。
    """
    await runtime.seed_template(namespace="")
    t = await runtime.config_store.get_template("tpl-1")
    assert t.namespace == ""
    assert t.deploy_subset()["namespace"] == ""


# ------------------------------- R1 具名 profile 全量导入/读回（隔离测试库）
@requires_lua
async def test_config_sync_roundtrips_named_profile(runtime):
    """完整载荷导入后读回：目标 sidecar 恰一个、名称完整；非法配置失败无写入。"""
    store = runtime.config_store
    lite_sc = {
        "runAsUser": 0, "runAsGroup": 0,
        "capabilities": {"add": ["SETUID", "SETGID", "SETFCAP"]},
        "seccompProfile": {"type": "Unconfined"},
        "appArmorProfile": {"type": "Localhost", "localhostProfile": "jiuwenbox-lite"},
    }
    sc = _sidecar("box", 8321)
    payload = _payload([_tpl("tpl-lite", sidecars=[sc])], [_scope(SCOPE, "tpl-lite")])
    # split_sync_payload 助手只识别 legacy 布尔字段，直接写三段式 wire 载荷
    sc_container = next(c for c in payload["containers"] if c["name"] == "box")
    sc_container["securityContext"] = lite_sc
    await store.config_sync(payload)
    tpl = await store.get_template("tpl-lite")
    assert tpl is not None
    assert [s["name"] for s in tpl.sidecars] == ["box"]
    box = tpl.sidecars[0]
    assert box["security_context"]["apparmor_profile"] == "jiuwenbox-lite"
    assert box["security_context"]["seccomp_unconfined"] is True
    assert box["security_context"]["apparmor_unconfined"] is False
    before_rows = deepcopy(tpl.sidecars)
    before_ver = tpl.deploy_ver()

    # 失败无写入：非法具名（带 localhost/ 前缀）同步被拒，前后表内容和模板版本均不变
    bad = deepcopy(payload)
    bad_container = next(c for c in bad["containers"] if c["name"] == "box")
    bad_container["securityContext"]["appArmorProfile"][
        "localhostProfile"] = "localhost/jiuwenbox-lite"
    with pytest.raises(InvalidParams, match="box"):
        await store.config_sync(bad)
    after = await store.get_template("tpl-lite")
    assert after is not None
    assert after.sidecars == before_rows
    assert after.deploy_ver() == before_ver

# coding: utf-8
"""创建可聊天的实例链:实例+容器模板+服务模板+服务资源+模型模板+Agent模板+Agent资源。

等价 jiuwenswarm-ee-lite 仓 e2e 的 chat_setup 夹具,用 argparse 便于 shell 调用。
用法:
  python seed_instance.py --manager http://127.0.0.1:8765 --identity http://127.0.0.1:8770 \
      --admin-password admin --user user1 --user-password user1 \
      --pod-compat E:/.../pod_shim --gateway http://127.0.0.1:19000 \
      --user-backend http://127.0.0.1:19013
"""

import argparse
import sys
import uuid

import httpx

# Windows 控制台默认 GBK,任何非 GBK 字符的 print 都会让整个种子中断——
# 统一重配置为 UTF-8(Jenkins/容器控制台按 UTF-8 解码,本地终端仅显示乱码不中断)。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001 - 非 TTY/已重配置场景忽略
        pass


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--manager", required=True)
    ap.add_argument("--identity", required=True)
    ap.add_argument("--gateway", required=True)
    ap.add_argument("--runtime", required=True)
    ap.add_argument("--user-web", required=True)
    ap.add_argument("--user-backend", required=True)
    ap.add_argument("--admin-password", required=True)
    ap.add_argument("--user", default="user1")
    ap.add_argument("--user-password", required=True)
    ap.add_argument("--user2-password", default="user2",
                    help="第二用户(user2)密码,多租用例用")
    ap.add_argument("--pod-compat", required=True, help="pod 兼容垫片目录(正斜杠)")
    ap.add_argument("--gateway-db", required=True, help="gateway.db 路径(写 cluster_identity)")
    ap.add_argument("--out-env", required=True, help="导出变量文件路径")
    args = ap.parse_args()

    base = args.manager.rstrip("/")
    POD_CONCURRENCY, SCOPE_CONCURRENCY = 20, 400
    idp = args.identity.rstrip("/")
    c = httpx.Client(timeout=30)

    # 1) admin 登录
    r = c.post(f"{idp}/v1/auth/token", data={
        "username": "admin", "password": args.admin_password})
    r.raise_for_status()
    admin = r.json()["access_token"]
    h = {"Authorization": f"Bearer {admin}"}
    print("[seed] admin 登录 OK")

    # 1.5) 清场上次残留的 shell-/cluster- 实例(manager 对 gateway_host 做唯一性校验且
    #     127.0.0.1/localhost 等价归一——旧实例不删,换拼写也建不了。对齐
    #     ee-lite e2e conftest._purge_stale_test_instances 的做法)
    try:
        r = c.get(f"{base}/api/v1/instances/", params={"page": 1, "page_size": 200},
                  headers=h)
        r.raise_for_status()
        data = r.json().get("data")
        rows = data.get("items") if isinstance(data, dict) else (data or [])
        for row in rows or []:
            name = str((row or {}).get("cluster_name") or (row or {}).get("jiuwenclaw_name") or "")
            jid_old = str((row or {}).get("cluster_id") or (row or {}).get("jiuwenclaw_id") or "")
            if jid_old and (name.startswith("shell-") or name.startswith("cluster-")):
                c.delete(f"{base}/api/v1/instances/{jid_old}", headers=h)
                print(f"[seed] 清理残留实例: {name} ({jid_old})")
    except Exception as exc:  # noqa: BLE001 - 清场失败不挡播种
        print(f"[seed] 残留实例清理跳过: {exc}")

    # 2) Sign in as the workspace user.
    r = c.post(f"{idp}/v1/auth/token", data={
        "username": args.user, "password": args.user_password})
    r.raise_for_status()
    user1 = r.json()["access_token"]

    # 3) 建实例(用户面 HTTP 上游登记到用户面后端)
    name = f"cluster-{uuid.uuid4().hex[:8]}"
    # gateway_host 等字段被 manager 唯一性校验:若已有实例占用某拼写,自动换另一种
    # (127.0.0.1 与 localhost 等价,仅登记字符串不同)。
    def _alt(url: str) -> str:
        return url.replace("127.0.0.1", "localhost")
    body = {
        "cluster_name": name,
        "gateway_host": _alt(args.gateway),
        "runtime_host": _alt(args.runtime),
        "user_web_host": _alt(args.user_web),
        "gateway_web_http_host": args.user_backend,
    }
    r = c.post(f"{base}/api/v1/instances/", headers=h, json=body)
    if r.status_code == 400 and "already in use" in r.text:
        # 换另一种拼写重试
        for key in ("gateway_host", "runtime_host", "user_web_host"):
            body[key] = body[key].replace("localhost", "127.0.0.1")
        r = c.post(f"{base}/api/v1/instances/", headers=h, json=body)
    assert r.status_code == 200, r.text
    jid = r.json()["data"].get("cluster_id") or r.json()["data"]["jiuwenclaw_id"]   # 真实 id(cluster 重命名后取 cluster_id)
    print(f"[seed] 实例 {name} → jid={jid} 创建 OK")

    # 3.5) identity 建组织 + 拉用户入组(企业准入要求聊天 group_id ∈ 用户
    #     组织——enterprise_backend resolve 的 group 校验查 identity orgs;
    #     用户面 WS 的 group_id 用本组织 id)
    r = c.post(f"{idp}/v1/orgs/", headers=h, json={
        "display_name": f"org-{jid[:8]}"})
    assert r.status_code == 200, r.text
    org_id = r.json()["group_id"]   # identity IAM 返回扁平对象(无 data 包装)
    r = c.post(f"{idp}/v1/orgs/{org_id}/members", headers=h, json={
        "user_ids": [args.user]})
    assert r.status_code == 200, r.text
    print(f"[seed] 组织 {org_id} 已建,{args.user} 已入组")

    # 3.6) user2(多租用例第二用户;幂等——已存在则直接复用)
    r = c.post(f"{idp}/v1/auth/token", data={
        "username": "user2", "password": args.user2_password})
    if r.status_code != 200:
        r = c.post(f"{idp}/v1/users/", headers=h, json={
            "display_name": "user2", "username": "user2",
            "password": args.user2_password, "is_admin": False})
        assert r.status_code == 200, r.text
        r = c.post(f"{idp}/v1/auth/token", data={
            "username": "user2", "password": args.user2_password})
        assert r.status_code == 200, r.text
    print("[seed] user2 就绪")

    # 3.7) org2(user1 的第二组织)+ 跨组织成员关系:
    #     user2 加入 org1、user1 加入 org2——多租用例靠组织差异区分租户。
    r = c.post(f"{idp}/v1/orgs/", headers=h, json={
        "display_name": f"org-{uuid.uuid4().hex[:8]}"})
    assert r.status_code == 200, r.text
    org2_id = r.json()["group_id"]
    r = c.post(f"{idp}/v1/orgs/{org_id}/members", headers=h, json={
        "user_ids": ["user2"]})
    assert r.status_code == 200, r.text
    r = c.post(f"{idp}/v1/orgs/{org2_id}/members", headers=h, json={
        "user_ids": [args.user]})
    assert r.status_code == 200, r.text
    print(f"[seed] org2 {org2_id} 已建,user1 入 org2、user2 入 org1 已拉通")

    # 4) 模型模板(mock LLM 不在此脚本内,由环境变量 MODEL_API_BASE 指定;可留空走占位)
    suffix = uuid.uuid4().hex[:8]
    import os
    model_api_base = os.environ.get("SEED_MODEL_API_BASE", "http://127.0.0.1:65501/v1")
    r = c.post(f"{base}/api/v1/model-templates", headers=h, json={
        "template_name": f"model-{suffix}",
        "model_type": ["default"],
        "api_base": model_api_base,
        "api_key": os.environ.get("SEED_MODEL_API_KEY", "sk-shell"),
        "model_id": os.environ.get("SEED_MODEL_NAME", "mock-model"),
        "model_provider": "OpenAI",
        "enable_streaming": True,
    })
    assert r.status_code == 200, r.text
    model_tid = r.json()["data"]["template_id"]
    print(f"[seed] 模型模板 {model_tid} OK")

    # 5) Agent 模板(default_model 槽位引用模型模板)
    r = c.post(f"{base}/api/v1/agent-templates/", headers=h, json={
        "template_name": f"agent-template-{suffix}",
        "template_ref": {"default_model": [model_tid]},
        "enabled": True,
    })
    assert r.status_code == 200, r.text
    agent_tid = r.json()["data"]["template_id"]

    # 6) Agent 资源(实例绑定;match_expr 空 = 无条件匹配所有用户,即"全员可用"
    #    ——实例准入由步骤 9 显式授权,match_expr 置空后上游 auto_bind 不再补写)
    r = c.post(f"{base}/api/v1/instances/{jid}/agent-resources", headers=h, json={
        "resource_name": f"agent-{suffix}",
        "ref_template_id": agent_tid,
        "match_exprs": [""],
    })
    assert r.status_code == 200, r.text
    bot_id = r.json()["data"]["items"][0]["resource_id"]

    # 6.5) Agent 模板/资源 B(多租用例第二 Agent;match_expr 空 = 全员可用)
    suffix2 = uuid.uuid4().hex[:8]
    r = c.post(f"{base}/api/v1/agent-templates/", headers=h, json={
        "template_name": f"agent-template-{suffix2}",
        "template_ref": {"default_model": [model_tid]},
        "enabled": True,
    })
    assert r.status_code == 200, r.text
    agent_tid2 = r.json()["data"]["template_id"]
    r = c.post(f"{base}/api/v1/instances/{jid}/agent-resources", headers=h, json={
        "resource_name": f"agent-{suffix2}",
        "ref_template_id": agent_tid2,
        "match_exprs": [""],
    })
    assert r.status_code == 200, r.text
    bot_id2 = r.json()["data"]["items"][0]["resource_id"]
    print(f"[seed] Agent B {bot_id2} OK(全员可用)")

    # 7) 容器模板(env:模型凭证改走模型模板,这里仅保留 edition/垫片/http 门)
    r = c.post(f"{base}/api/v1/container-templates", headers=h, json={
        "template_name": f"container-{suffix}",
        "container_id": f"agent-{suffix}",
        "name": "agent",
        "image": "local/agentserver:shell",
        "ports": [{"name": "sse", "containerPort": 18092}],
        "env": [
            {"name": "JIUWENSWARM_EDITION", "value": "enterprise"},
            {"name": "JIUWENSWARM_CONFIG_SOURCE", "value": "enterprise"},
            {"name": "AGENT_HTTP_ENABLED", "value": "true"},
            # 垫片路径用占位符:SubprocessPodClient 部署期按 runtime 进程 env
            # 展开(展开源=lib/services.sh 注入的 LITE_POD_COMPAT_PATH)——
            # 模板存字面绝对路径的话,shell 目录一调整旧模板即失效。
            {"name": "PYTHONPATH", "value": "${LITE_POD_COMPAT_PATH}"},
            {"name": "GATEWAY_SQLITE_PATH", "value": "${GATEWAY_SQLITE_PATH}"},
            {"name": "GATEWAY_DB_TYPE", "value": "sqlite"},
        ],
    })
    assert r.status_code == 200, r.text
    container_id = r.json()["data"]["container_id"]

    # 8) 服务模板 + 服务资源(ready_timeout 放宽应对冷启动;
    #    并发显式声明:单 pod 20、scope 200——不传则落运行时模板默认 2/3。
    #    max_pods=⌈scope/pod⌉=10,由 autoscaler 维护)
    r = c.post(f"{base}/api/v1/service-config-templates", headers=h, json={
        "template_name": f"service-{suffix}",
        "main_container_id": container_id,
        "min_idle_pods": 1,
        "ready_timeout": 600,
        "pod_concurrency": POD_CONCURRENCY,
        "scope_concurrency": SCOPE_CONCURRENCY,
    })
    assert r.status_code == 200, r.text
    service_tid = r.json()["data"]["template_id"]
    r = c.post(f"{base}/api/v1/instances/{jid}/service-resources", headers=h, json={
        "resource_name": f"service-resource-{suffix}",
        "ref_template_id": service_tid,
        "match_exprs": [""],
    })
    assert r.status_code == 200, r.text
    svc_rid = r.json()["data"]["items"][0]["resource_id"]

    # 9) 授权本实例的全部测试用户(match_expr 已置空,上游 auto_bind 不再
#    自动补写 instance_grant,准入必须显式授权;上游已下线 agent_definition
#    实体——agent_name 直接取实例 Agent 资源的 resource_name)
    r = c.post(f"{base}/api/v1/instances/{jid}/users", headers=h, json={
        "ids": [args.user, "user2"],
    })
    assert r.status_code == 200, r.text
    print(f"[seed] 已授权 {args.user}/user2 使用实例")

    # 9.5) cluster_identity(用户面准入的实例身份):gateway tip 的
    #     user_plane_auth 需要 gateway 库 cluster_identity 唯一行才知道自己
    #     属于哪个实例,而 manager 的推送尚未实现该类型(agent-runtime 全仓
    #     无引用)——seed 直接写行,上游补齐推送后本段可删。
    import sqlite3
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    gconn = sqlite3.connect(args.gateway_db)
    # 上游契约:cluster_identity 全表恰好一行(repo.get() 见多行即
    # MultipleResultsFound)——先清历史行(历次 bind 的 INSERT OR REPLACE
    # 因自增 id 会堆积)再写唯一行。
    gconn.execute("DELETE FROM cluster_identity")
    gconn.execute(
        "INSERT INTO cluster_identity "
        "(cluster_id, cluster_name, namespace, revision, data, created_at, updated_at) "
        "VALUES (?, ?, 'default', 1, NULL, ?, ?)",
        (jid, name, now, now),
    )
    # 9.6) preferred_language 默认中文:上游解析链 用户行 → __default__ 行 →
    #     yaml → "en"——首登无任何行时前端会被切英文。只写 __default__ 兜底行
    #     (覆盖所有用户);用户自己的行由登录/偏好保存流程自动创建。
    gconn.execute("DELETE FROM user_preference WHERE user_id = '__default__'")
    gconn.execute(
        "INSERT INTO user_preference (user_id, preferred_language, revision, "
        "created_at, updated_at) VALUES ('__default__', 'zh', 1, ?, ?)",
        (now, now),
    )
    gconn.commit()
    gconn.close()
    print("[seed] preferred_language=zh 已写入 gateway 库(__default__)")

    # 供 61-chat.sh source 使用
    env_file = args.out_env
    with open(env_file, "w", encoding="utf-8") as f:
        f.write(f"SEED_JID={jid}\n")
        f.write(f"SEED_POD_CONCURRENCY={POD_CONCURRENCY}\n")
        f.write(f"SEED_SCOPE_CONCURRENCY={SCOPE_CONCURRENCY}\n")
        f.write(f"SEED_ORG={org_id}\n")
        f.write(f"SEED_BOT={bot_id}\n")
        f.write(f"SEED_TOKEN={user1}\n")
        f.write(f"SEED_ORG2={org2_id}\n")
        f.write(f"SEED_BOT2={bot_id2}\n")
        f.write(f"SEED_USER2=user2\n")
        f.write(f"SEED_USER2_PASSWORD={args.user2_password}\n")
    print(f"[seed] 实例链就绪(jid={jid} bot={bot_id} org={org_id}),环境已写入 {env_file}")


if __name__ == "__main__":
    main()

---
id: F_20261208_1144_csi-volume-source
title: 运行时模板支持 CSI 卷源（SPIRE workload API 等套接字卷）
type: F
author: taoliankuan123
author_email: 467460833@qq.com
modules:
  - foundation/openjiuwen_runtime/foundation/config_contract
  - applications/agent_runtime
  - applications/manager
files:
  - foundation/openjiuwen_runtime/foundation/config_contract/container_spec.py
  - foundation/openjiuwen_runtime/foundation/config_contract/mounts.py
  - foundation/openjiuwen_runtime/foundation/config_contract/containers.py
  - applications/agent_runtime/src/agent_runtime/spec_fields.py
  - applications/agent_runtime/src/agent_runtime/resource_manager/k8s.py
designs: []
design_note: 无独立设计——方案在会话中给出（contract 白名单 + 渲染分支两层）并获用户确认后直接开发；改动范围小（契约扩展点单一、渲染沿用既有共享登记簿写法），未命中 jw-design 的多方案取舍条件。
---

# 运行时模板支持 CSI 卷源（SPIRE workload API 等套接字卷）

## 关联依据

- 设计：无独立设计（见 design_note）。
- spec：`.agents/agent-docs/specs/agent_runtime/config-plane-api.md`（templates.volumes / containers.volumeMounts 契约）、`session-manager.md`（mounts.py / containers.py / 卷 join 章节）、`resource-manager.md`（卷挂载渲染章节）——本次均已同步。
- 日期：2026-12-08。
- 实际实施范围：模板级 volumes 白名单新增 `csi` 卷源（driver 必填 / readOnly / volumeAttributes），全链路打通：foundation 契约校验（canonical_volumes + fuse_mounts + canonical_csi_mounts + canonical 容器七挂载族）→ agent_runtime K8s 渲染（V1CSIVolumeSource + 跨容器共享登记簿 csi_seen）→ deploy_fingerprint 空 csi_mounts 投影 → Manager 保存前预检（复用 foundation 校验，零改动自动生效）。前端无需改动（volumes 在 UI 为 JSON 文本域）。

## 决策归属与关系

- 既有「卷源恰一 + K8s spec.volumes 同构」契约（2026-09 统一规范形）继续有效；本次为该白名单的**扩项**（六源 → 七源），未改变任何既有卷源语义。
- `_scoped_volume_name` / `pvc_seen`/`nfs_seen` 共享登记簿写法（防 kubelet 同源卷二挂死锁）直接沿用；csi_seen 与之同册。
- 指纹兼容口径续写 `spec_fields.deploy_fingerprint` 既有「新增字段空值投影省略」先例（secret_mounts 空 / restart_policy None / 探针 command None 同款）。

## 上下文与跨边界影响（按需）

- 背景：SPIRE 亲和（`csi.spiffe.io` workload API 套接字卷）要求 Pod 挂 CSI 卷；此前模板 volumes 仅六源，保存模板即在 Manager 预检被拒（`must have exactly one volume source among [...]`）。
- 跨边界链路：Manager 模板保存（wire JSON）→ foundation `validate_service_config_payload`（预检，与 Runtime 同套规则）→ config_sync 落库（模板 volumes JSON 列 + 容器 fused `csi_mounts`）→ RM `_build_pod_body` 渲染 Pod。载体均为既有 JSON 列/Redis pod_spec_json，无新存储；旧数据无 csi_mounts 键由 `normalize_pod_spec._fill_defaults` 补 `[]`，指纹投影弹出空列表保持存量 Pod hash 不变。
- 已证实：foundation 校验层与 Manager 预检共用（validate.py 聚合），契约改动自动对 Manager 生效（测试覆盖）。

## 实际实现与开发决策

1. **卷源 internal 形态**：`{"kind": "csi", "csi_driver": str, "csi_read_only": bool, "csi_attributes": dict|None, "name"}`。csi.readOnly 归一为显式 bool（缺省 False，显式 false 与省略同形——规范形幂等）；volumeAttributes 键排序存储（JSON 列形态确定）。不支持 `nodePublishSecretRef`（未知键 → 400，拒绝矩阵固化；后续需要时按既有扩项模式加）。
2. **readOnly 语义（开发决策，非设计遗留）**：模板级 `csi.readOnly` 是**该卷挂载的 read_only 缺省**（fuse 落定），mount 级显式 readOnly 覆盖——k8s 实际生效面是 `volumeMount.readOnly`。渲染时 V1CSIVolumeSource.read_only 镜像 mount 级值；跨容器共享时卷级取首现容器（同 PVC 既有语义及其锁定测试）。
3. **渲染共享键**：`(driver, volumeAttributes 键值对元组)`——mount 级 read_only 是挂载侧属性不参与共享；同 (driver, attributes) 只建一个 Pod 级卷，main/sidecar/init sidecar 共挂（SPIRE workload API 形态）。
4. **指纹兼容**：`deploy_fingerprint` 弹出空 `csi_mounts`（新增挂载族晚于存量 Pod 上线，`_fill_defaults` 补的 `[]` 不得改变旧配置 hash）；非空 csi_mounts 正常参与指纹（配置 CSI 卷 → A 类日落重部署）。
5. **subPath**：CSI 卷不支持（fuse 既有守卫自动拒绝，错误文案沿用）。

## 与设计的偏差

无（无独立设计；开发中第 1/2 点为方案确认时未细化处的实现决策）。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-08 / contract 层（canonical_volumes 拒绝矩阵 + CSI join + mounts 规范形/指纹稳定性） | 本地工作区（develop 分支未提交），Windows Python 3.13 | `uv run pytest tests/session_manager/test_container_spec.py tests/session_manager/test_mounts.py tests/resource_manager/test_k8s_pod_body.py -q`（agent_runtime） | 通过（165 passed） | 无 |
| 2026-12-08 / agent_runtime 全量 | 同上 | `uv run pytest -q` | 757 passed / 9 skipped / **3 failed（均为未改动树上同样失败的既有环境失败**：test_visualization_api、test_link_material_sync、test_link_profile_runtime——git stash 对照验证；另 test_probe_death_purges 在全量偶发、单跑必过，与改动无关） | 3 个既有环境失败（SSL 证书验证/环境依赖），与本次改动无关 |
| 2026-12-08 / Manager 预检（csi 卷过预检 / 缺 driver 拒绝） | 同上 | `uv run pytest tests/unit_tests/manager/test_runtime_config_validation.py -q`（manager_server） | 6 passed | 无 |
| 2026-12-08 / Manager 全量单测（回归） | 同上 | `uv run pytest tests/unit_tests -q --tb=no` | 除既有失败（test_user_web_tls 5 例、test_management_authentication 2 例，stash 对照确认与改动无关）外，卷/规范形相关文件全绿 | 既有环境失败与本次改动无关 |

### 可见行为、副作用与证据有效范围

- 模板保存（Manager UI/API）：`{"name": "spire-workload-api", "csi": {"driver": "csi.spiffe.io", "readOnly": true}}` 不再被预检拒绝；缺 driver / 未知键 / 坏 volumeAttributes 报 foundation 契约错误原文。
- Pod 渲染：`V1Volume(csi=V1CSIVolumeSource(driver, read_only, volume_attributes))` + 各容器 volumeMounts 按名引用；断言覆盖单容器、跨容器共享、异 attributes 不去重（test_k8s_pod_body）。
- 证据对应本地工作区未提交候选（develop 基线 + 本次改动）；真环境（SPIRE driver 安装、实际挂载）未验证——需要带 csi driver 的集群回归。

## 验证结论

- 已证明范围：契约校验（含拒绝矩阵）、wire→canonical→渲染全链单测、Manager 预检与指纹兼容（存量 hash 不变用例 test_no_secret_preserves_pre_upgrade_pod_hash 同口径扩展）。
- 未覆盖或未通过的承诺：真 K8s 集群 + 已安装 CSI driver 的端到端挂载（冒烟脚本未含 CSI 卷场景）。
- 可支持的交付判断：功能代码与回归门禁满足；真环境验证按下表遗留项待发版前冒烟补充。

### 覆盖与资料同步

- 已盘点/理解：卷链路全部触点（contract/mounts/containers/spec_fields/k8s.py/validate.py/Manager 预检）；`validate_agent_mounts` 确认无生产调用方（遗留入口，未动）。
- 已检视/验证：见上表；3+7 个既有环境失败经 stash 对照排除。
- 已同步资料：三个 spec（config-plane-api / session-manager / resource-manager）卷族章节；本 feature。前端 volumes 为 JSON 文本域，无校验枚举需更新。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| nodePublishSecretRef 不支持 | 有意取舍（SPIRE 场景不需要；缩小首个契约面） | 配置该键 → 400（未知键，错误信息明确） | 出现真实需求时按本次扩项模式补 csi 分支 + 拒绝矩阵 + spec |
| 真环境 CSI 挂载未验证 | 范围外（需已装 csi.spiffe.io driver 的集群） | 单测/Manager 预检已覆盖契约面 | 发版前 `./scripts/integration_smoke.sh` 增补 CSI 卷场景或手工 Pod 验证 |
| `_render_volume_mounts` 共享时 CSI 卷级 read_only 取首现值 | 沿用 PVC 既有语义（跨容器 mount 只读标志不一致时卷级首现胜出） | 与 PVC 同款锁定测试；语义收紧（→400）另立决策 | 出现真实冲突场景时评估收紧 |

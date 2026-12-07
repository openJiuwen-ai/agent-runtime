---
id: 2026-12-runtime-template-init-container
title: "运行时模板 initContainer 装配模式 + 容器模板 restartPolicy"
type: F
author: taoliankuan123
author_email: "467460833@qq.com"
modules:
  - applications/agent_runtime
  - applications/agent_runtime/session_manager
  - applications/agent_runtime/resource_manager
  - applications/manager
  - foundation/openjiuwen_runtime
files:
  - applications/agent_runtime/src/agent_runtime/spec_fields.py
  - applications/agent_runtime/src/agent_runtime/session_manager/models.py
  - applications/agent_runtime/src/agent_runtime/session_manager/config_store.py
  - applications/agent_runtime/src/agent_runtime/resource_manager/k8s.py
  - foundation/openjiuwen_runtime/foundation/config_contract/containers.py
  - foundation/openjiuwen_runtime/foundation/config_contract/container_spec.py
  - foundation/openjiuwen_runtime/foundation/config_contract/template_spec.py
  - foundation/openjiuwen_runtime/foundation/config_contract/validate.py
  - applications/manager/manager_server/src
  - applications/manager/manager_web/src
designs: []
design_note: "依据外部 spiffe 方案 v2（非本仓 D 资产）；两级分工、指纹兼容与被否方案记录在本文，无独立设计"
created: 2026-12-06
author_note: "作者取自本文件在仓库中的首次提交（2026-12-06 15:27）"
---

# 运行时模板 initContainer 装配模式 + 容器模板 restartPolicy

- 日期:2026-12-04
- 里程碑 / commit:（未提交,分支 feat/runtime-template-init-container-restartpolicy）
- 涉及模块:session_manager / resource_manager / foundation(config_contract) / manager_server

## 背景与动机

spire-helper(SPIRE SVID 轮换助手)sidecar 落地需要「**先于 AgentServer 启动 + 常驻自愈 + exec 就绪探针 + args 可配**」。现状两级模板(容器模板/运行时模板)都表达不了:

1. 运行时模板的 sidecar 只能进 `spec.containers[]`,无法声明为 `spec.initContainers[]`(先启动);
2. 容器模板没有 per-container `restartPolicy` 字段(init 容器的 `restartPolicy: Always` 常驻自愈无法表达);
3. 就绪探针 wire 契约只有 httpGet/tcpSocket,spire-helper 需要的 `exec`(探测 socket 文件存在)会被 400。

目标集群 v1.19.16,`initContainers[] + restartPolicy: Always` 为 pre-native-sidecar 经典模式(k8s 原生,零内核改动)。

## 方案

- **两级分工**(确认过,见 spiffe 方案 v2):`restartPolicy` 是容器自身属性,随**容器模板**定义(下拉三选 Always/OnFailure/Never,默认 Always);哪个 sidecar 以 init 形态先启动、多个 init sidecar 的启动顺序,归**运行时模板**(装配层)。
- wire 表达:容器 wire 新增 `restartPolicy`;模板 wire 新增 `init_sidecar_container_ids`——`sidecar_container_ids` 的**有序子集**(元素资格 = 已绑定 sidecar,列表序 = k8s initContainers 启动顺序,天然支持链式依赖),不做 name 排序。
- **探针 exec 仅 sidecar 合法**(主容器恒 httpGet 的 RM 渲染不变式不动);`exec.command` 必填非空,path 无意义(填了 400);exec 不打端口,sidecar「探针需 ports」约束对 exec 豁免。
- **渲染规则**:init 标记的容器渲染进 `spec.initContainers[]` 且 `restartPolicy` 透传容器模板值;普通容器**恒不渲染**该字段(k8s 普通容器无 per-container restartPolicy,跟随 pod 级)——容器模板配了 restartPolicy 但未标记 init 时静默不生效,由「仅 init 装配时才透传」的渲染层约束兜底。**k8s 对 initContainers 的 `restartPolicy` 只接受 `Always`**;容器模板虽保留三值 wire,`OnFailure`/`Never` 在 init 装配时由 `hydrate_containers` 400 拒绝(渲染层再兜底 `DeployFailed`),不会下发到 apiserver。**存量行缺省(`restart_policy=None`)在 init 装配时渲染为 `Always`**——k8s 要求 init 容器带 readinessProbe 必须带 `restartPolicy=Always`,不兜底会被 apiserver 422 拒绝(2026-12-06 tlk 真环境实测:存量 jiuwenbox 模板勾 init 后 Pod 创建全部失败,`50b251b5` 修复)。系统 link-material-init 追加在模板声明 init 之后(--once 完成型不依赖 Always 常驻型,k8s 1.19 pre-native 与 1.28+ native sidecar 两种语义下都安全)。
- **指纹兼容**(沿用 secret_mounts/pod_labels 投影省略模式):canonical 新增键 `restart_policy`(None = 未配置)与探针 `command`(None),`deploy_fingerprint` 投影中**弹出 None 值**(fingerprint 只滤顶层 None,嵌套 None 必须显式弹出才能与新增前存量 hash 相等);pod_spec 新增 `init_sidecars`(顶层键,None 自动被滤)。不配置新字段 → 存量 deploy_ver 不变、渲染产物逐字节一致 → 零误日落。
- init 形态容器与普通 sidecar **同册共享卷登记簿**(spire-socket 类 emptyDir 跨 init/主容器共享同一 Pod 卷)。

被否方案:per-sidecar `deployment_position` 标记对象数组(改 sidecar_container_ids 形态,动指纹/导入导出/管理面多处,弃);`spec.containers[]` 渲染 restartPolicy 后由 apiserver 拒(把校验推到集群侧,错误不可见,弃)。

## 实现

- **foundation(config_contract,Manager 预检/Runtime config_sync 单源)**:
  - `containers.py`:canonical 容器 +`restart_policy` 键(`_canonical_restart_policy` 三值校验);探针 canonical 5→6 键(+`command`),`_PROBE_TYPES` +exec,exec 分支校验(command 必填/path 拒绝/主容器拒);`normalize_pod_spec` 补 `init_sidecars`(**保序**,与 sidecars 的 name 排序刻意不同)+`_fill_defaults` 补 `restart_policy`;新增 `normalize_init_containers`(保序宽容归一)。
  - `container_spec.py`:wire 白名单 +`restartPolicy`,探针 wire +exec(`exec.command` 必填,与 httpGet/tcpSocket 互斥,port 等值检查仅 http/tcp);容器表 TableDefinition +`restart_policy` 列;行往返(`container_row_from_spec`/`container_spec_from_row`)。
  - `template_spec.py`:`hydrate_containers` 增 `init_sidecar_specs` 参数——**init 是装配位,按 name 从普通 sidecars 拆出再合并校验**(同名容器只渲染一次),init 列表保序、普通 sidecar 仍 name 升序;`template_split_kwargs` 解析 `init_sidecar_container_ids`(无重复、必须 ⊆ sidecar_container_ids、未挂载卷检查覆盖 init 容器)。
  - `validate.py`:阶段 1 校验 init 引用类型。
- **agent_runtime**:
  - `spec_fields.py`:`DEPLOY_FIELDS` +`init_sidecars`;`deploy_fingerprint` 弹出 `restart_policy`/探针 `command` 的 None(存量 hash 对齐)。
  - `session_manager/models.py`:Template +`init_sidecars` 字段(保序归一)。
  - `session_manager/config_store.py`:模板表 +`init_sidecar_container_ids` 列(存量库须手工 ALTER 补列,见「影响面」);`template_from_row` fail-closed 水合 init 引用;`_parse_payload`/`row_from_template_split`/`TemplateSync` 全链透传。
  - `resource_manager/k8s.py`:`_build_pod_body` 渲染 `init_sidecars` → `spec.initContainers[]`(restartPolicy 透传、共享卷登记簿、`find_container_conflict`/保留名检查覆盖 init);`_build_container` +exec 探针分支(V1ExecAction)+ `restart_policy` 参数(仅 init 调用方传且仅接受 `Always`)。
- **manager_server**:
  - schema:容器模板 Create(默认 Always)/Update/Out +`restart_policy`(Literal 三值);运行时模板 Create/Update/Out +`init_sidecar_container_ids`。
  - `service_config_container.py`:`_JSON_WIRE_KEYS` +restart_policy 透传(wire↔列)、create/update/预检 spec_keys。
  - `service_config_template.py`:行构造/Out/绑定存在性校验(init ⊆ sidecar)/target_row/runtime_keys。
  - `runtime_config_sync.py`:下发投影 wire +`init_sidecar_container_ids`(非法子集 → 模板跳过并告警),`_TEMPLATE_WIRE_KEYS` 白名单。
  - `models/template_models.py` 双表列(模板表 `init_sidecar_container_ids` + 容器表 `restart_policy`;存量库须手工 ALTER 补列,见「影响面」)。
  - `deployment_defaults.py`(部署默认导入):容器字段/别名 +restartPolicy;模板 init 引用重映射与子集校验。
  - `import_export/cluster.py`:bindings 表新增 role=`init_sidecar` 行(item_index = 启动顺序),导入仅在确有行时落键(无行 = 未标记,保持 None)。
- **manager_web 管理面编辑器**(前端位于本仓 `applications/manager/manager_web`):
  - 容器模板编辑器「启动与环境」段新增 restartPolicy 下拉(Always 默认/OnFailure/Never),附「仅 initContainer 形态生效」提示;表单态与 body 构建遵循「Round-trip all source properties」既有模式——**存量行未配置(null)时键保持缺省**,避免无关编辑引入 Always 造成无谓指纹日落。
  - 运行时模板编辑器 Sidecar 行新增 **initContainer 勾选框**(空行禁用)+「**优先创建顺序**」下拉(≥2 个 init 时出现,选项即启动序列);行容器变更/删除/内联容器保存全部联动收敛有序子集(init 始终 ⊆ sidecars);提交时兜底过滤失效引用,全部取消时下发 null 清空标记。
  - 导出导入往返:`templateToWire` 携带 `init_sidecar_container_ids`(保序)/容器 wire 携带 `restartPolicy`;导入过滤越界引用、重映射 container_id 同批同后缀。
  - 验证:tsc 0 错;`node --test` 189/193(4 个失败为存量:react-test-renderer 依赖缺失 ×3、agentTemplateCatalog 未 stub ed0d3f70 新增的 source-config 加载,与本次改动无关);新增 restartPolicy 往返/init 标记导入导出用例 3 个。

## 验证

- 单测(基于 rebase 后 48e0f098):`applications/agent_runtime` **728 passed**(唯一失败 test_link_material_sync 为 Windows 下 POSIX 权限位断言,平台性存量);manager 改动模块定向 **87 passed**(test_deployment_defaults/container_template_schema/template_routers/import_export×2/template_disable_guard/runtime_online_full_sync)。
- 前端:tsc 0 错;`node --test` 189/193(4 个失败为存量:react-test-renderer 依赖缺失 ×3、agentTemplateCatalog 未 stub ed0d3f70 新增的 source-config 加载,与本改动无关);新增 restartPolicy 往返/init 标记导入导出用例 3 个。
- 冒烟脚本(`_smoke_init_container.py`,验证后已删):wire 解析 restartPolicy/exec;canonical 幂等;exec/restartPolicy 非法值 400;hydrate init 保序+拆分;`validate_service_config_payload` init 子集校验;**deploy_fingerprint 存量配置 hash 不变**(补键前后相等)、init 配置/顺序变化 hash 变化;k8s 渲染 initContainers+restartPolicy:Always+exec 探针、legacy 配置渲染无 init_containers 字段(逐字节兼容)。
- 存量失败(与 develop 一致,非本改动引入):test_visualization_api(job 计数过期)、test_link_material_sync(Windows 权限位)、manager_web react-test-renderer 缺失等。

## 影响面

- spiffe 方案 §4 的最终配置形态已可表达:`spec.initContainers[spire-helper]` + `restartPolicy: Always` + exec 探针 + args,共享 emptyDir socket 卷。
- 存量部署:不配置新字段时渲染产物与现状一致(deploy_ver 不变、渲染字节级相同)。
- **本变更无需手工 ALTER**(表结构演进冻结:扩展走既有预留列,零 DDL)。存储语义已在同批更新的《企业版数据库表结构》登记——`service_config_template.reserve5`(json)存 init 形态 sidecar 有序子集、`service_config_container.reserve1`(string(256))存容器级 restartPolicy,Manager 库与 Agent-Runtime 库两侧同名表的 `reserve1~5` 均随建表自带(`with_reserve_columns`),存量库与新建库无差异。代码实际读写的就是 reserve 列(runtime `config_store.py`/`container_spec.py` 与 manager `template_models.py` 同一认领口径)。⚠️ 本文档曾有一版写具名列 ALTER(`init_sidecar_container_ids JSON` / `restart_policy VARCHAR(16)`),与最终实现不符,已废弃;如某环境已照旧版执行过,具名列可保留(代码不读,无副作用),无需回滚。
- 管理面编辑器(manager_web,前端在本仓):容器模板「启动与环境」段 restartPolicy 下拉(Always 默认;存量行未配置时键缺省,无关编辑不引入 Always 日落);运行时模板 Sidecar 行 initContainer 勾选 + 优先创建顺序下拉(≥2 个 init 时出现),行变更/删除/内联保存全联动收敛有序子集;导出导入携带 init_sidecar_container_ids(保序)+restartPolicy。
- 遗留:k8s 1.19 pre-native 语义下 Always-init 阻塞性依赖 kubelet「Running 即放行」行为(spiffe 方案已确认可行性),1.28+ 集群为 native sidecar 语义。

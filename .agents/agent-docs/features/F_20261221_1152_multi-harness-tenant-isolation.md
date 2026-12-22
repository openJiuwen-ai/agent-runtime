---
id: F_20261221_1152_multi-harness-tenant-isolation
title: multi-harness 租户隔离：工作目录、历史、检查点和会话表按租户分开
type: F
author: wangmingqi
author_email: wangmingqi@huawei.com
modules:
  - service/openjiuwen_runtime/multi_harness
files:
  - service/openjiuwen_runtime/multi_harness/app/tenancy.py
  - service/openjiuwen_runtime/multi_harness/app/server.py
  - service/openjiuwen_runtime/multi_harness/app/chat_service.py
  - service/openjiuwen_runtime/multi_harness/host/sessions.py
  - service/openjiuwen_runtime/multi_harness/host/journal.py
  - service/openjiuwen_runtime/multi_harness/tests/test_tenancy.py
  - service/openjiuwen_runtime/multi_harness/deploy/README.md
  - service/openjiuwen_runtime/multi_harness/providers/claudecode/harness.py
  - service/openjiuwen_runtime/multi_harness/providers/claudecode/options.py
  - service/openjiuwen_runtime/multi_harness/tests/test_claudecode.py
  - service/openjiuwen_runtime/multi_harness/tests/test_claudecode_home.py
  - service/openjiuwen_runtime/multi_harness/ARCHITECTURE.md
  - service/openjiuwen_runtime/multi_harness/deploy/config_sync.example.json
designs: []
design_note: 无独立 D 文档。本模块的设计只在 service/openjiuwen_runtime/multi_harness/ARCHITECTURE.md 第 9 节维护（2026-12-10 由用户确认），本次照它实现。2026-12-22 的修订（Claude Code 保留租户目录作工作目录、配置目录按租户分）同样由用户在对话中确认，记在“实施演进与修订”。
---

# multi-harness 租户隔离：工作目录、历史、检查点和会话表按租户分开

## 关联依据

- 设计：`service/openjiuwen_runtime/multi_harness/ARCHITECTURE.md` 第 9 节。
- spec：`.agents/agent-docs/specs/` 下没有 multi_harness 的 spec，本次没有新建。身份头的约定写在 ARCHITECTURE.md 9.1 和 `deploy/README.md` 的"租户"一节。
- 日期：2026-12-21。
- 实际实施范围：`app` 层认租户、拒绝缺身份的请求、按租户键派生工作目录；`host` 层的时间线和会话表按租户分开。适配器没改。

## 决策归属与关系

设计第 9 节是本次的依据，原结论全部沿用，只补了一条（见"与设计的偏差"）。没有替代任何已有记录。

## 上下文与跨边界影响

- **已证实**：gateway 给运行时拼请求头的函数是 `identity_headers`（gateway 镜像内 `agent_gateway/southbound/data/rest_map.py`）。在 ns `multi-harness` 的 gateway Pod 里直接调用它核对过：Web 用户没有组织时发 `X-User-Id`、`X-Bot-Id`，不发 `X-Group-Id`；信封里没有路由身份时只发 `X-User-Id`。这是对函数的调用，没有抓真实请求。
- **已证实**：gateway 拿会话元数据里的 `agent_id` 当智能体身份的兜底（`channel_manager/web/app_web_handlers.py` 里 a4p 恢复会话那一段），所以对外回报的 `agent_id` 保持是进程级的值。
- **待核实**：Web 以外的渠道是不是都带这些头。

## 实际实现与开发决策

- 租户键和带租户键的 `agent_id` 算在 `app/tenancy.py` 的 `Tenant` 里，算一次往下传。`agent_id` 的值是"进程级 `agent_id`、冒号、租户键"，留着前一段是因为几个运行时会共用同一个库。
- 会话表按"作用域加会话 id"认，作用域是宿主给的不透明对象（这里就是租户），`host` 层不认识租户。资源闸门仍按整个进程算。
- 时间线的每个方法带上 `agent_id`，不再在构造时固定一个。
- 沿用设计、没有另做选择的部分：工作目录 `<根>/<租户键>/`；检查点靠上下文里的 `agent_id` 自然分开；等答复的审批、等接棒的插话跟着会话表一起按租户认。

## 与设计的偏差

设计 9.1 原文是"涉及会话的请求缺了这三个头就拒绝"。实现时用户或机器人缺了才拒绝，组织缺了按 `default` 算。原因是 gateway 只在组织非空时才发 `X-Group-Id`，照原文实现，没有组织的 Web 用户会全部被拒。用户 2026-12-21 确认按 `default` 归一，已写回 ARCHITECTURE.md 9.1。

## 实际执行与证据

基线是 `dea8015a`（改动前 181 通过、6 跳过），候选是 2026-12-21 的工作区改动，未提交。

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-21 / 单元与 HTTP 入口测试 | 候选工作区；Python 3.13.15，依赖取自 `applications/agent_runtime/.venv`（starlette 0.46.2、pytest 8.3.5、SQLAlchemy 2.1.9、aiomysql 0.2.0）；假 harness | 在 `service/openjiuwen_runtime/multi_harness` 下执行 `PYTHONPATH=<仓库根>/service <该 .venv>/bin/python -m pytest -q` | 通过：199 通过、6 跳过 | 跳过的 6 个：2 个真机 CLI 用例（要 `MULTI_HARNESS_LIVE=1`），4 个真库用例（见下一行） |
| 2026-12-21 / 真库测试 | 同上，加一个一次性的 MariaDB 11.8.9 容器（`127.0.0.1:33306`，测完已删） | 同上命令，另设 `MULTI_HARNESS_TEST_DB_URL`，只跑 `tests/test_db_stores.py` | 通过：4 个 | 只跑了 MariaDB，PostgreSQL 没跑 |
| 2026-12-21 / 验收用例能不能拦住问题 | 同第一行 | 把隔离逐项故意弄坏，再跑 `tests/test_tenancy.py` 和 `tests/test_tool_approval.py` | 7 项全部有用例失败：时间线不分租户、会话表不分租户、工作目录不分租户、不拒绝缺身份、空 group 不归一、审批和插话状态不分租户、检查点不分租户 | 在临时副本上做的，脚本没有入库 |

### 可见行为、副作用与证据有效范围

验收用例都从 HTTP 入口进，身份头像 gateway 那样放在请求头里，断言的是独立读出来的东西：文件系统里的目录名、会话表里的条目、历史接口返回的记录。

- 同一个会话 id 在两个租户下是两个会话，各有各的厂商进程和工作目录。
- B 列不出、读不到、删不掉 A 的会话；B 的停止键停不了 A 的那一轮，也作废不了 A 排队中的插话；B 抄对了请求号和卡片号也答不了 A 的审批。
- 缺用户或机器人头时，每个涉及会话的端点都回 `UNAUTHORIZED`，流式的以一帧 `is_complete` 的错误收尾；健康检查和推送通道不带身份也能用。
- B 续不上 A 的检查点。

证据对应候选工作区和上面的依赖版本。gateway 升级、身份头的拼法变了，或者换了数据库方言，相关结论要重验。

## 验证结论

- 已证明范围：假 harness 下从 HTTP 入口进来的租户隔离；时间线落 MariaDB 时按 `agent_id` 分开存取。
- 未覆盖或未通过的承诺：真集群上用真实 gateway 和真实 CLI 的验证没有做；Web 以外的渠道没有核对。
- 可支持的交付判断：代码、测试和自查完成，还没有第二个人检视；上线前还需要真集群验证。

### 覆盖与资料同步

- 已盘点：`app`、`host` 两层里所有按会话 id 存取的位置，以及 gateway 侧拼请求头和读会话元数据的两处代码。
- 已理解：请求从入口到会话表、时间线、检查点和工作目录的链路。
- 已检视：开发者自己按 `jw-review` 把本次差异过了一遍，没发现代码问题；查出并补齐了 `ARCHITECTURE.md` 第 5 节三处还按旧机制写的地方（会话目录防路径逃逸、会话层和时间线的小节）。没有经过第二个人检视。
- 已验证：见上一节。
- 同步过的资料：`ARCHITECTURE.md` 第 5.8、5.9、5.11、7.4、9、10 节，`deploy/README.md`。`multi-harness-progress.md` 是用户的个人笔记，没有改，其中"工作目录是 `<根>/<会话 id>`"的说法已经过时。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| 真集群验证 | 未执行 | 换镜像后在 ns `multi-harness` 用两个用户实测 | 构建镜像、导入节点后，照 `tests/live/e2e_http.py` 和 `gateway_client_probe.py` 跑一遍 |
| 旧数据不迁 | 有意取舍（设计 9.5） | 升级后旧会话的历史和检查点读不到，旧的 `<根>/<会话 id>` 目录不再使用。2026-12-22 起旧的 `<根>/<租户键>/` 目录也不再使用，Claude Code 升级前的对话记录留在原来给整个进程设的 `CLAUDE_CONFIG_DIR` 里，这些会话续不上 | 无 |
| 没有路由身份的请求会被拒绝 | 按设计，只有空 group 归一 | 只带 `X-User-Id` 的调用回 `UNAUTHORIZED` | 其他渠道逐个核对它们发的头 |
| `CLAUDE_CONFIG_DIR` 在工作目录根下面（2026-12-22 已不成立） | 部署配置，设计没规定它的位置 | 当时它和租户目录同级，多个 Pod 共用。上游 !1062 之后 Claude Code 的配置目录是每个租户的 `<租户目录>/.claude-home/`，模板里原来给整个进程设的那个不再传给 CLI，留着不起作用。见下面“实施演进与修订” | 无 |

## 实施演进与修订（发生时填写）

### 2026-12-22 合入上游 !1062，Claude Code 保留“子进程直接用租户目录”

- **原结论与适用范围**：本记录依据的设计第 9.2 节——租户的工作目录是 `<根>/<租户键>/`，所有会话共用，不按会话分目录。`CLAUDE_CONFIG_DIR` 的位置设计没有规定，由部署配置决定。
- **新证据与原因**：上游合并请求 !1062（sandrew0916 提，squash 成 `3e749ce3`，父提交 `8b8e210d`）把三家的布局一起改了：租户目录名加 harness 前缀；HOME 从临时目录或进程级变量改进租户目录，同租户的会话共享；子进程的工作目录改成按会话分的 `projects/<日期>/chat-<n>/work/`，另开 `outputs/`，系统提示后面加一句产物引导。它和 `35038473` 同父并行。最后这一半和 [F_20261222_1058_multi-harness-tenant-read-hardening](F_20261222_1058_multi-harness-tenant-read-hardening.md) 的前提“工作目录就是租户目录”冲突：`--settings` 挡的是工作目录之外，工作目录缩成单个会话的目录之后，新会话的文件工具读不到同一个租户在旧会话里写的文件，“不按会话分目录”的理由也就不成立了。
- **最终变化**（用户 2026-12-22 在对话里逐条定；已实现，未提交）：只调 Claude Code 一家，codex、dsh 保持上游的做法。
  - 采用：租户目录 `<根>/claude_<租户键>/`；`CLAUDE_CONFIG_DIR` 是 `<租户目录>/.claude-home/`，一租户一份，由适配器指定，宿主环境里的不传给子进程；关会话只删没有租户目录时用的临时目录。
  - 不采用：按会话分的 `work/`、用 `--add-dir` 开放 `outputs/`、系统提示后面加引导。子进程仍以租户目录为工作目录，系统提示原样传。
  - 落点：`git merge up/feature/multi-harness`，一处文本冲突在 `providers/claudecode/options.py` 的 `build_env` 文档串；之后在 `providers/claudecode/harness.py` 和 `options.py` 里去掉任务目录那部分。上游的 `kit/task_dirs.py` 留给 codex、dsh 用。部署示例去掉了给整个进程设的 `CLAUDE_CONFIG_DIR`。
- **旧结论的效力**：“一个租户一个工作目录、所有会话共用”对 Claude Code 继续有效，目录名多了前缀。“不迁旧数据”的范围扩大，见遗留表。codex、dsh 的工作目录现在是按会话分的，这一点本记录原先的结论没有覆盖，以 `ARCHITECTURE.md` 9.2 为准。
- **影响与同步**：对 gateway 的接口和契约不变。`ARCHITECTURE.md` 第 5 节的不变量、8.2、8.4、8.6、9.2、9.4、9.5、10 节，`deploy/README.md` 的 Claude Code、续跑、租户、环境变量四处，`deploy/config_sync.example.json` 已同步。新增两条用例：`tests/test_claudecode.py` 的 `test_started_process_runs_in_the_tenant_working_directory_itself`，`tests/test_claudecode_home.py` 的 `test_the_managed_config_dir_replaces_the_one_set_for_the_whole_process`。
- **验证**：见下表。codex、dsh 的任务目录、`outputs/` 和提示引导只读了代码，没有在真实 CLI 上验证。检视机器人指出的“同租户的会话互相覆写共享 HOME 里的 `config.toml` 和 `cordis.patch.yml`”，在合并后的代码里还在，没有处理，也没有复现。Claude Code 没有这个问题，它的系统提示和 MCP 配置走命令行参数。

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-22 / 单元与 HTTP 入口测试 | 候选工作区（`35038473` 合入 `3e749ce3`，加 Claude Code 的调整，未提交）；Python 3.13.15，依赖取自 `applications/agent_runtime/.venv`；假 CLI | 同“实际执行与证据”第一行 | 通过：351 通过、7 跳过。纯合并状态（不含调整）是 349 通过、7 跳过 | 跳过的 7 个同前：3 个真机用例见下一行，4 个真库用例没有重跑 |
| 2026-12-22 / 真机用例 | 同上；本机 Claude Code 2.1.332，和 Pod 里同版本 | 设 `MULTI_HARNESS_LIVE=1`，只跑 `tests/test_claudecode_live.py` | 通过：3 个 | 这三条用例自己关了会话持久化，不写对话记录 |
| 2026-12-22 / 对话记录落在哪、换进程能不能续上、别的租户能不能续 | 同上 | 探测脚本走真实的 `ClaudeCodeHarness`，两个临时目录当两个租户；放在 `/tmp`，没有入库 | 记录在 `<租户目录>/.claude-home/projects/<租户目录编码>/<会话 id>.jsonl`。换进程带检查点续跑，答出了上一个进程告诉它的暗号，会话 id 不变。另一个租户拿这个会话 id 续跑，答“不知道”，换了新的会话 id。宿主进程设的 `CLAUDE_CONFIG_DIR` 全程没被写入 | 没有上真集群 |
| 2026-12-22 / 新增用例能不能拦住问题 | 同第一行 | 把 Claude Code 的两个文件换回纯合并版本，跑 `tests/test_claudecode.py` 和 `tests/test_claudecode_home.py` | `test_started_process_runs_in_the_tenant_working_directory_itself` 失败，报 cwd 是 `…/chat-1/work`；其余 50 条通过 | 脚本没有入库 |

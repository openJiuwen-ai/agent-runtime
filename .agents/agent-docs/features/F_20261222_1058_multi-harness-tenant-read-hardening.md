---
id: F_20261222_1058_multi-harness-tenant-read-hardening
title: multi-harness 轻量加固：Claude Code 文件工具不出租户目录，厂商子进程不带口令
type: F
author: wangmingqi
author_email: wangmingqi@huawei.com
modules:
  - service/openjiuwen_runtime/multi_harness
files:
  - service/openjiuwen_runtime/multi_harness/providers/env.py
  - service/openjiuwen_runtime/multi_harness/providers/claudecode/options.py
  - service/openjiuwen_runtime/multi_harness/providers/codex/options.py
  - service/openjiuwen_runtime/multi_harness/providers/dsh/options.py
  - service/openjiuwen_runtime/multi_harness/tests/test_claudecode.py
  - service/openjiuwen_runtime/multi_harness/tests/test_provider_env.py
  - service/openjiuwen_runtime/multi_harness/tests/test_claudecode_live.py
  - service/openjiuwen_runtime/multi_harness/ARCHITECTURE.md
  - service/openjiuwen_runtime/multi_harness/deploy/README.md
designs: []
design_note: 无独立 D 文档。本模块的设计只在 service/openjiuwen_runtime/multi_harness/ARCHITECTURE.md 维护，本次的结论写在第 9.4 节，做到哪一档由用户 2026-12-22 在对话中确认。
---

# multi-harness 轻量加固：Claude Code 文件工具不出租户目录，厂商子进程不带口令

## 关联依据

- 设计：`service/openjiuwen_runtime/multi_harness/ARCHITECTURE.md` 第 9.4 节（2026-12-22 改写）。
- spec：`.agents/agent-docs/specs/` 下没有 multi_harness 的 spec，本次没有新建。
- 日期：2026-12-22。
- 起因：用户问"租户 A 强行访问租户 B 的工作目录，能不能读到"。核对下来能读：审批请求发给发起人自己，CLI 没有沙箱，子进程还继承了宿主的全部环境变量，平台口令都在里面。用户在"轻量加固、容器级隔离、暂不处理"里选了轻量加固。
- 实际实施范围：`providers` 层。契约、宿主、对外接口没有动。

## 决策归属与关系

9.4 原来的结论"挡不住故意去读，做到的是不串、不是防读"仍然成立。这次在它上面加了两条限制，并把还挡不住的部分写清楚，没有替代已有记录。

没有单独走设计阶段：改动只在一个模块，不改契约和公开接口，档位的取舍用户已经定了。这个判断在提交计划审批时告知过用户。

## 上下文与跨边界影响

- **已证实**（ns `multi-harness`，2026-12-21 至 22）：Pod 以 uid 1000 运行，整块持久卷读写挂载，租户目录和共用的 `.claude` 在同一块挂载下，目录权限 755；镜像里没有 bubblewrap；Pod 的环境里有网关库、管理面库、身份中心库的口令，多个 `*_ROOT_PASSWORD`，模型令牌 `ANTHROPIC_AUTH_TOKEN`，OBS 密钥等。只看了变量名，没有看值。
- **已证实**：三个适配器的 `build_env` 原先都把 `os.environ` 原样交给子进程，各自只去掉自家的前缀变量。
- **已证实**（Claude Code 官方文档 `code.claude.com/docs/en/permissions` 和 `/sandboxing`）：`permissions.blockReadsOutsideWorkingDirectories` 和 `permissions.blockWritesOutsideWorkingDirectories` 让文件工具在所有权限模式下拒绝工作目录之外的路径，`bypassPermissions` 也包括；它们不管 shell 命令；Claude Code 自带的 Bash 沙箱在 Linux 上要另装 bubblewrap，官方说明它不是安全边界。
- **已证实**：平台 Secret 模板（`deploy/jiuwenswarm-ee/templates/configmap-secret.template.yaml`）里的口令变量名全部命中过滤词。
- **已证实**（ns `multi-harness` 的持久卷，2026-12-22）：共用的 `.claude` 目录里没有全局的 MCP 配置、技能和 `settings.json`。没有哪个消费者依赖"厂商子进程继承平台口令"。
- **已证实**（2.1.332 实测）：`setting_sources` 放开 `user` 之后，`CLAUDE_CONFIG_DIR/settings.json` 里的 `permissions.additionalDirectories` 能把别的目录加成工作目录；同一份文件里把这两个开关关掉不起作用，命令行上的设置优先。
- **待核实**：codex、dsh 各自的沙箱对读工作目录之外的路径怎么处理。本次没有动它们。

## 实际实现与开发决策

- **Claude Code 的文件工具只认租户目录。** `build_argv` 在 `--setting-sources` 之后固定追加 `--settings`，内容是上面两个开关（`providers/claudecode/options.py` 的 `_WORKSPACE_SETTINGS`）。不做成配置项：这是宿主定的边界，审批也不该放得开。工作目录之外确实要读写的目录走已有的 `add_dirs`。
- 没有用 `--restricted`：它连 Bash 一起去掉。
- **子进程环境去掉口令类变量。** 新增 `providers/env.py` 的 `inheritable_env(keep=())`，按变量名过滤。三个适配器以它为起点，各自留下自己调模型用的凭据：claudecode 留 `ANTHROPIC_AUTH_TOKEN` 和 `ANTHROPIC_API_KEY`，codex 留 `OPENAI_API_KEY`，dsh 留 `OPENAI_API_KEY` 和 `DEEPSEEK_API_KEY`。其余逻辑和顺序不变，配置里的 `env` 仍然原样传。
- **为什么按名字过滤，不用白名单。** 白名单是用户 2026-12-10 否过的做法。按名字过滤改动小，也不会因为漏列了一个普通变量让租户的工具跑不起来。代价是名字里没有这些词的口令会漏过去，已经写进部署说明。
- **为什么连 codex、dsh 一起改。** 口令外泄和用哪家适配器无关，三家的写法又相同。提交计划里把这一点单列出来，用户审批时没有去掉。
- **为什么把 `ANTHROPIC_API_KEY` 和 `DEEPSEEK_API_KEY` 也留下。** 它们是这两家 CLI 认的另一个凭据名。只留部署说明里写的那个名字，直接用另一个名字注入的部署升级后会连不上模型。
- "本会话始终允许"按工具名放行（`providers/claudecode/harness.py` 的 `_session_allow`）没有改，见"已知遗留"。

## 与设计的偏差

没有。9.4 是按实际实现写的。

## 实际执行与证据

基线是 `8b8e210d`（199 通过、6 跳过），候选是 2026-12-22 的工作区改动，未提交。

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-22 / 单元与 HTTP 入口测试 | 候选工作区；Python 3.13.15，依赖取自 `applications/agent_runtime/.venv`；假 CLI | 在 `service/openjiuwen_runtime/multi_harness` 下执行 `PYTHONPATH=<仓库根>/service <该 .venv>/bin/python -m pytest -q` | 通过：306 通过、7 跳过 | 跳过的 7 个：3 个真机用例（见下一行），4 个真库用例（本次没有碰存储，没有重跑） |
| 2026-12-22 / 真机用例 | 同上；本机 Claude Code 2.1.332，和 Pod 里同版本；独立的 `CLAUDE_CONFIG_DIR` | 设 `MULTI_HARNESS_LIVE=1`，只跑 `tests/test_claudecode_live.py` | 通过：3 个，含新增的"文件工具读工作目录之外被拒绝，不发审批" | 模型是否照指示调用工具由模型决定，用例靠"先读自己目录"做对照 |
| 2026-12-22 / 开关行为实测 | 同上；探测脚本走真实的 `ClaudeCodeHarness`（当时经 `extra_args` 带上 `--settings`），脚本放在 `/tmp`，没有入库 | `manual` 模式 9 步，`bypassPermissions` 模式 3 步，明细见下 | 和预期一致 | `Grep`：这套配置下模型没有这个工具，没有测到 |
| 2026-12-22 / 放开配置来源时开关还管不管用 | 同上；`setting_sources` 设成 `user`，在独立的 `CLAUDE_CONFIG_DIR` 里放 `settings.json` | 两种配置各跑一步，明细见下 | 开关关不掉；`additionalDirectories` 能把别的目录加回来 | 只测了 `user` 这一个来源；`project`、`local` 没测 |
| 2026-12-22 / 用例能不能拦住问题 | 同第一行 | 把包拷到 `/tmp`，逐项把保护弄坏，再跑 `tests/test_claudecode.py` 和 `tests/test_provider_env.py` | 6 项都有用例失败：去掉 `--settings`（4 条）、开关键名拼错（4 条）、环境过滤失效（103 条）、Claude Code 不留模型令牌（3 条）、dsh 不留 `OPENAI_API_KEY`（2 条）、过滤词去掉 `TOKEN`（15 条）；还原后 142 条全过 | 脚本没有入库 |

开关行为的实测明细（Claude Code 2.1.332）：

- `manual` 模式：读自己目录成功，没有审批。写自己目录发审批，这是原有行为，放行后成功。`Read`、`Write` 碰外面的路径被拒绝，没有审批，报错点名了 `permissions.blockReadsOutsideWorkingDirectories`。`Edit` 因为读不了外面的文件，也就改不了。工作目录里指向外面的符号链接、`/tmp` 下的绝对路径，都被拒绝，报错把符号链接解析后的路径写了出来。新进程用 `--resume` 续上了同一个会话，记录文件落在工作目录之外的配置目录。`cat ../tenantB/secret.txt` 发来了 Bash 审批，放行后读到了内容。
- `bypassPermissions` 模式（本机以 root 跑，设 `IS_SANDBOX=1` 让 CLI 接受这个模式）：读外面同样被拒绝。shell 那一步是模型自己拒绝执行的，不算拦截，这个模式下 shell 命令没有审批。
- 在聊天框里发 `/add-dir ../tenantB`：CLI 回"此环境不可用"，之后读外面仍被拒绝。
- `setting_sources` 放开 `user`：`settings.json` 里写 `additionalDirectories` 指向 tenantB 之后，读 tenantB 的文件成功，没有审批。换成在 `settings.json` 里把两个开关设成 `false`，读外面仍被拒绝。

### 可见行为、副作用与证据有效范围

- 证据对应候选工作区、CLI 2.1.332 和上面的依赖版本。CLI 升级后开关的行为要重验，真机用例是为此加的。
- 有意的行为变化：模型用文件工具读写租户目录之外的路径会被拒绝，`/tmp` 下的临时文件也算，只能改用 shell 命令并走审批；子进程的环境里不再有口令类变量。
- 这些限制要重建镜像、重新部署之后才在集群上生效，本次没有部署。

## 验证结论

- 已证明范围：假 CLI 下命令行和环境变量的拼装；本机真实 CLI 上文件工具的拒绝行为和续跑；三个适配器的环境过滤。
- 未覆盖：真集群；`Grep` 和 `Glob`（模型没有这两个工具）；codex、dsh 的文件工具；`blockWritesOutsideWorkingDirectories` 对 Claude Code 写到自己配置目录的文件有没有影响（本次会话没有用上）。
- 可支持的交付判断：代码、测试、自查完成，未提交，没有第二个人检视。

### 覆盖与资料同步

- 已盘点：三个适配器的 `build_argv` 和 `build_env`；部署模板里的口令变量名；Pod 的运行身份、挂载和环境变量名。
- 已理解：审批请求从 CLI 到宿主再回到 CLI 的链路；`--settings` 和 `--setting-sources` 各管什么。
- 已检视：开发者自己按 `jw-review` 把本次差异过了一遍。
- 已验证：见上一节。
- 同步过的资料：`ARCHITECTURE.md` 第 8、9.4、9.5、10 节；`deploy/README.md` 的 Claude Code、Codex、DSH 三节和新增的"子进程环境"。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| shell 命令仍能读别的租户 | 有意取舍（轻量档） | `manual` 模式下审批问的是发起人，自己同意就过；`bypassPermissions` 下不问 | 要挡住只能每个租户一个容器，属于设计改动 |
| "本会话始终允许"按工具名放行 | 既有行为，没有改 | 对 Bash 选过一次之后，本会话后面的 shell 命令都不再问，包括读外面的路径 | 要改得先重新定审批的语义，单独再议 |
| 放开 `user` 配置来源后，共用配置目录能把别的目录加回来 | 既有的配置项，默认不放开 | 共用的 `CLAUDE_CONFIG_DIR/settings.json` 写一行 `additionalDirectories` 就对所有租户生效。文件工具写不到那里，shell 命令写要过审批。2026-12-22 修订：配置目录已改成每租户一份的 `.claude-home/`，在租户目录里面，只影响自己；“文件工具写不到那里”不再成立，能否写进去没有测 | 部署说明和 9.4 里写了别放开；真要放开，先定这个目录谁能写 |
| 模型令牌在子进程的环境里 | CLI 调模型要用 | 租户能读到平台共用的模型令牌 | 同一个用户身份下没有简单的办法，容器级隔离才能解决 |
| 按名字过滤会漏掉命名不合约定的口令 | 有意取舍 | 部署说明里写了命名约定 | 真有需要再考虑白名单或按名字放行的配置项 |
| codex、dsh 的文件工具没有加限制 | 范围外 | 没有核对它们各自的沙箱对读路径怎么处理 | 要加之前先实测各自的做法 |
| 真集群验证 | 未执行 | 重建镜像、导入节点、换模板后，在 ns `multi-harness` 用两个用户实测 | 由用户决定 |

## 实施演进与修订（发生时填写）

### 2026-12-22 合入上游 !1062，第一条限制的前提靠一条新决定保住

- **原结论与适用范围**：第一条限制“Claude Code 的文件工具只认租户目录”，前提是子进程的工作目录就是租户目录。遗留表里“放开 `user` 配置来源”一项，是按“配置目录所有租户共用、在租户目录外面”写的。
- **新证据与原因**：上游 !1062 把子进程的工作目录改成按会话分的 `work/`。工作目录一缩小，这条限制挡住的范围跟着缩小，新会话的文件工具读不到同一个租户在旧会话里写的文件。
- **最终变化**：用户 2026-12-22 决定，Claude Code 不采用按会话分目录，子进程仍以租户目录为工作目录，不追加可写目录，系统提示原样；配置目录改成每个租户一份的 `<租户目录>/.claude-home/`，这一条采用。codex、dsh 不动。实现经过和其余证据记在 [F_20261221_1152_multi-harness-tenant-isolation](F_20261221_1152_multi-harness-tenant-isolation.md) 的“实施演进与修订”。
- **旧结论的效力**：第一条限制的含义不变。遗留表那一项要改读：配置目录现在每个租户一份，在它自己的租户目录里面，写它只影响自己，不再是“对所有租户生效”；“文件工具写不到那里”不再成立，文件工具能不能写进 `.claude-home/` 没有测。放开配置来源后仍能借此把别的租户的目录加回来，照旧别放开。
- **影响与同步**：`ARCHITECTURE.md` 9.4 的两条、`deploy/README.md` 的 Claude Code 一节已按新的事实改写。`_WORKSPACE_SETTINGS` 的注释和 `test_file_tools_are_confined_to_the_working_directory` 的说明里“共用的配置目录在租户目录外面”的说法已改。
- **验证**：候选工作区（合并加 Claude Code 的调整，未提交）上重跑三条真机用例，3 个通过。“文件工具读工作目录之外被拒绝，不发审批”在新的配置目录下仍然成立。

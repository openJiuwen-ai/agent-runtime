---
description: Shared instructions for AI coding assistants in agent-runtime.
---

# AGENTS.md

Shared instructions for AI coding assistants working in `agent-runtime`.
Keep this file specific, factual, and cross-tool. Prefer nearby code and
tests over assumptions.

多模块嵌套 git 仓库（独立于外层 jiuwenclaw，提交分开做）。各模块以自身 `pyproject.toml`（或 `package.json`）为准。

## What This Repo Is

- `applications/agent_runtime/`: 核心模块——旁路式会话编排服务（Session Manager + Resource Manager；gateway 直连 AgentServer Pod，服务只做控制面）。详细开发指引见 `applications/agent_runtime/AGENTS.md`。
- `applications/manager/`: 管理面（`manager_server` / `manager_web`）与身份中心（`identity_center`）。
- `service/`: `openjiuwen_runtime` 服务框架（`App` / `Envelope` / `SystemContext` / `bootstrap` / `config` / `auth`）。
- `foundation/`: 基础设施层（`db` / `config` / `log` / `messaging` / `security` / `audit`）。
- `management/`: 部署与进程管理 SDK（`deployments/{docker,k8s,subprocess}`、`session`）。
- `applications/echo/`: `App` 范式参考（**不是** `a2a_service`）。
- `applications/{a2a_service,observability,periodic_job,runtime_capabilities,versatile_adapter}/`: 其余应用与适配模块。
- `deploy/`、`docker/`: 企业版部署脚本、配置模板与镜像构建。
- `docs/`: 平台用户文档（`docs/jiuwenswarm-ee/{zh,en}/`），与 `agent_runtime` 内部开发文档分离。

## Instruction Priority

- Follow system, tool, and user instructions first, then this file, then module-local `AGENTS.md` (e.g. `applications/agent_runtime/AGENTS.md`) and `.agents/agent-docs/specs/`.
- Before changing behavior, inspect the touched module, its specs/contracts, and nearby tests.
- Prefer small, targeted diffs. Do not refactor unrelated areas opportunistically.

## 注释与日志

- 代码注释（含 docstring）与日志打印一律使用英文，禁止中文或其他非英文内容；用户可见的多语言文案通过 i18n 资源维护。

## Commands

核心模块 `applications/agent_runtime/`（Python 3.11–3.13）：

```bash
cd applications/agent_runtime
uv sync --extra local
uv run pytest
```

文档索引与元数据同步（仓库根目录执行，依赖系统 Python 与 PyYAML）：

```bash
python3 .agents/skills/jw-design/scripts/sync_documents.py
```

其余测试、真环境冒烟、多副本部署与压测命令见 `applications/agent_runtime/AGENTS.md`。

## AI coding 流程与文档基础设施

本仓库项目级 skill 维护在 `.agents/skills/`，按当前任务阶段读取：

- `.agents/skills/jw-coding-flow/SKILL.md`：需求、设计、开发、检视与交付的流程入口。
- `.agents/skills/jw-design/SKILL.md`：仅设计阶段，包含设计概览、架构和特性方案参考。
- `.agents/skills/jw-dev/SKILL.md`：开发、测试、契约同步及 feature / bugfix 记忆维护。
- `.agents/skills/jw-review/SKILL.md`：代码检视入口；按 agent-runtime 技术定位、模块 AGENTS/spec 审视工作区、提交或分支差异，核对跨层影响、兼容与回归证据并交接复查，不限定 PR 场景。
- `.agents/skills/jw-testing/SKILL.md`：独立撰写与维护转测文档，输出暂存本地被忽略的 `designs/testing/`，不进入设计生命周期或索引。

**编码开发必须使用 jw-coding-flow**：凡是实现特性、修复缺陷、重构或补写测试等改动代码的任务，动手前先读取
`.agents/skills/jw-coding-flow/SKILL.md`，按其阶段路由与强制要求选择 `jw-design` / `jw-dev` 等阶段 skill，不得跳过直接改代码。

开发或检视 `applications/agent_runtime/` 相关改动前，必须先读 [agent_runtime 模块 AGENTS.md](applications/agent_runtime/AGENTS.md)
与 [spec 速览](.agents/agent-docs/specs/agent_runtime/README.md)。

实际资产位于 `.agents/agent-docs/` 的 `designs/`、`specs/`、`features/`、`bugfix/`。
新 design 使用 `D-YYYYMMDD-HHMM-<slug>`；feature / bugfix 使用 `F_` / `B_` 加 `YYYYMMDD_HHMM` 和主题。时间均采用 Asia/Singapore，
精确到分钟；历史文件名与编号不调整，spec 沿用原命名规则。具体位置与交接规则见对应 skill。
提交、推送、PR 遵循仓库及用户约定，不自动提交或推送。

## D / F / B / S 文档约定

本节的元数据、注册、迁移及 `sync_documents.py` 写作同步要求仅适用于受管文档资产（D/F/B/S）。技能、模板及 workflow/rule 文件自身按普通文档维护，不因使用 Markdown 而触发资产命名、取号、关联登记、生命周期、迁移或写入同步。

文档根目录为 `.agents/agent-docs/`；元数据、作者与索引规则见 `.agents/skills/jw-design/references/document-metadata.md`。

| 类型 | 用途 | 位置 |
|---|---|---|
| D | 开发前方案、取舍与真实评审/确认 | `designs/proposals/` → `active/` → `archive/`，保留历史标识与 HLD 语义权威 |
| F | 实际实施、开发决策、设计偏差、验证与遗留 | 新文件直接放 `features/F_YYYYMMDD_HHMM_<slug>.md`，不再分模块子目录 |
| B | 故障现象、根因、修复决策与回归证据 | `bugfix/<module>/B_YYYYMMDD_HHMM_<slug>.md` |
| S | 当前有效契约、接口、状态与不变量 | `specs/<module>/S_NN_<slug>.md`（历史文件保留原名） |

受管文档（含说明与生成索引）必须有 YAML frontmatter。`author` 使用创建时仓库有效的 Git `user.name`，`author_email` 使用对应 `user.email`；后续普通修改不覆盖原作者。
不再使用 `owner` 字段；历史 `owner` 即 `author`。只有原 `owner`/`author` 均不存在且无法可靠追溯时才以 `null` 和 `author_note` 明示；模板占位在创建时由工具填入。
F/B 必须显式声明 `designs`；有 D 填完整标识列表，无独立 D 填 `[]` 并写 `design_note`，历史待核实用 `null` 并说明。
`modules`/`files` 记录实际模块和代码范围，不能用作者表示长期维护权或把历史设计当成当前实现事实。

写作、修改、迁移受管文档后在本任务中自动执行：

```bash
python3 .agents/skills/jw-design/scripts/sync_documents.py --document <本次新建文档路径>
```

仅刷新索引时省略 `--document`。工具维护根总索引及 D/F/B/S 分类索引，F 平铺后通过作者、模块、文件和关联 D 定位，不手工改索引。
这项同步是写作收尾，不安装 watcher/Git hook，不授权提交；检视阶段保持候选只读。转测资料继续由 `jw-testing` 独立管理，不进入正式索引。

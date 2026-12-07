---
id: README
title: 设计资产
type: D
author: wangmingqi
author_email: wangmingqi@huawei.com
modules: []
files: []
author_note: 2026-12-04 随文档基础设施迁入时建立
---

# 设计资产

本目录保存 agent-runtime 各模块及跨模块设计。设计规则与模板由
[`jw-design`](../../skills/jw-design/SKILL.md) 提供，开发记忆与交付生命周期由
[`jw-dev`](../../skills/jw-dev/SKILL.md) 维护，阶段与字段定义见 [lifecycle.md](../../skills/jw-design/references/lifecycle.md)。

| 目录或文件 | 用途 |
|---|---|
| `proposals/` | 起草、评审、已批准待开发或已否决设计 |
| `active/` | 已批准并实际进入开发的设计 |
| `archive/` | 已交付、被取代或终止的设计 |
| `INDEX.md` | 自动生成的索引，模块内按生命周期展示 |

新设计使用 `D-YYYYMMDD-HHMM-<slug>/design.md`，时间为 Asia/Singapore、精确到分钟。
主题属于完整标识，建档后不随评审或阶段迁移改名。

## 迁入的历史设计

2026-12-04 文档基础设施迁移时，原 `applications/agent_runtime/docs/design/` 下的 5 份设计以**原文件名**平铺迁入 `archive/`：
它们对应的模块均已实现并多轮演进，故 `status: shipped` / `stage: archive`。这些文件不是标准的 `D-…/design.md` 目录形态，
因此**不进入 `designs/INDEX.md` 的自动索引**，通过下表和总索引定位。

| 文件 | 内容 | 备注 |
|---|---|---|
| [Agent-Runtime-HLD.md](archive/Agent-Runtime-HLD.md) | 架构总览 / 接口契约 / 场景 A–N / Redis 键表 | **语义权威，冲突以它为准**；§9 维护实现与验收状态 |
| [session-manager-design.md](archive/session-manager-design.md) | SM 详细设计（Lua 全文） | 正文「状态：draft」为 2026-08-05 历史快照；当前契约以 [SM 规格](../specs/agent_runtime/session-manager.md) 为准 |
| [resource-manager-design.md](archive/resource-manager-design.md) | RM 详细设计（Lua 全文） | 同上；当前契约以 [RM 规格](../specs/agent_runtime/resource-manager.md) 为准 |
| [routing-deploy-mode-design.md](archive/routing-deploy-mode-design.md) | routing 供给模式（外部预建 Pod，零 K8s 权限）设计定稿 | 正文自带实现状态 |
| [http-sse-link-mtls-design.md](archive/http-sse-link-mtls-design.md) | 内部链路 mTLS 的身份、信任、持久化和多实例设计 | 跨仓设计，本仓实现 Runtime 角色 |

> **Lua 全文双份维护**：`session_manager/lua_scripts.py`、`resource_manager/lua_scripts.py` 与上述 SM/RM 两份设计文档各存一份脚本全文，改脚本时必须同步。

## 设计与实施的边界

设计是开发前资产，使用 `jw-design` 的唯一 `design.md` 模板；管理字段留在 frontmatter，
评审与方案修订按日期记录，不要求递增版本。开发后的实施、实际决策、偏差和验证证据写入 [features](../features/)，
不回填设计；设计保留验证方案与通过条件。归档设计属于历史证据，当前行为仍须核对代码和 specs。

`modules` 声明相关模块目录，省略固定的 `applications/agent_runtime/` 前缀（如 `session_manager`），
其他模块填相对仓库根的路径（如 `manager`、`service/openjiuwen_runtime`）。
跨模块设计在各模块下展示；缺少该字段的设计归入「未分类」，`domain` 仅作为领域信息保留。

## 转测资料

`designs/testing/` 存放转测文档，由 [`jw-testing`](../../skills/jw-testing/SKILL.md) 独立管理，
**被 Git 忽略、仅本地保存**，不进入设计索引或生命周期。

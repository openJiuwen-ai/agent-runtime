---
id: README
title: 实施与决策归档（features）写作规范
type: F
author: wangmingqi
author_email: wangmingqi@huawei.com
modules: []
files: []
designs: []
design_note: 说明文档，不对应具体实施
author_note: 由 2026-08-24 文档重组时建立的 feature/README.md 迁入；作者取首次提交者
---

# 实施与决策归档（features）写作规范

本目录是**项目记忆**：**较大改动**（新功能 / 行为变化 / 重构 / 部署形态变化 / 里程碑）新建一个文档，记录背景、方案定案、验证证据；**小的修复（局部 bugfix、注释/文案）不用建**。git commit 是事实源，这里的文档提供可读叙事与验收数据，回答「当时为什么这么改、怎么验证的」——这些恰恰是 commit message 和代码里读不出来的。

文档清单由 `sync_documents.py` 从各文档 frontmatter 自动生成，见 [INDEX.md](INDEX.md)；不手工维护索引表。

## 写作规范

- **时机**：改动定稿时随改动一起写。
- **命名**：新文档 `F_YYYYMMDD_HHMM_<slug>.md`，时间为 Asia/Singapore、精确到分钟，直接平铺在本目录。2026-12 迁入的历史文档保留原文件名 `YYYY-MM-<slug>.md`，不重命名、不重编号。
- **结构**：复制 [`jw-dev` 的 feature 模板](../../skills/jw-dev/assets/templates/feature.md)，裁剪不适用的小节。历史文档的「背景与动机 / 方案 / 实现 / 验证 / 影响面」结构同样可接受。
- **元数据**：YAML frontmatter 是强制的。`designs` 显式声明关联的设计标识；没有独立设计时写 `designs: []` 并用 `design_note` 说明原因，不虚构设计编号。
- **内容纪律**：
  - 「与需求方确认的决策」逐条列出——这是防止后人重新踩已否决方案的关键。
  - 验证写实测数据（pytest 计数、e2e 结果、延迟数字），不写「已验证」三个字。
  - 被否方案与理由值得记；accepted-but-superseded 的决策标注演进关系。
  - 涉及存量库 schema 变更时，写明**先发版还是先 ALTER/DROP**，并给出具体 SQL。
- **颗粒度**：一次连贯的改动一份（一个 milestone / 一个有分量的 feature / 一次重构或文档重组），不求与 commit 一一对应。拿不准要不要建时，判据：半年后还有没有人需要知道「当时为什么这么改」。

## 与其他记录的分工

| 想知道什么 | 去哪看 |
|---|---|
| 系统现在应该是什么样（契约） | [`specs/agent_runtime/`](../specs/agent_runtime/) |
| 当初为什么这样设计、有哪些取舍 | [`designs/archive/`](../designs/archive/) |
| 某次改动为什么做、怎么验证的 | 本目录 |
| 某个故障为什么坏、为什么这样修 | [`bugfix/agent_runtime/`](../bugfix/agent_runtime/)（根因值得复用时才建） |

完整的决策归属、续写与替代规则见 [decision-records.md](../../skills/jw-design/references/decision-records.md)。

## 反模式

- **把 commit message 复制粘贴当 feature**：feature 要写 commit 写不下的东西（拒绝的方案、设计思路、follow-up）。
- **在元信息里写 commit hash 占位**：旧文档里的「待提交」「`<本提交 hash>`」会长期滞留。版本信息在验证记录里按实际值写，提交后再补。
- **N 多个小 feature 文档**：一次连贯的改动归档为**一份**，多 commit 落地也只归一份。

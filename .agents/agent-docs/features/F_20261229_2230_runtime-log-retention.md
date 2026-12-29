---
id: F_20261229_2230_runtime-log-retention
title: 运行日志按保留天数与总容量清理
type: F
author: xiaoxd16
author_email: xiaoxundong@huawei.com
modules:
  - foundation
files:
  - foundation/openjiuwen_runtime/foundation/log/handler.py
  - foundation/openjiuwen_runtime/foundation/config/logging.yaml
  - foundation/tests/resources/config/max_bytes_logging.yaml
  - foundation/tests/unit_tests/test_log.py
designs: []
design_note: 沿用 agent-runtime Issue 97 给出的轮转触发和最旧归档优先策略，范围仅限现有日志处理器。
---

# 运行日志按保留天数与总容量清理

[openJiuwen/agent-runtime Issue #97](https://gitcode.com/openJiuwen/agent-runtime/issues/97) 要求运行日志在轮转时按时间和磁盘占用清理。此处记录 2026 年 12 月 29 日的实现与本地验证。

## 配置

在运行时日志 YAML 的 `handlers.file` 下设置。以下示例对单个日志文件及其压缩归档保留七天，合计目标容量为 100 MiB。

```yaml
maxBytes: 10485760
backupCount: 20
maxAgeDays: 7
maxTotalBytes: 104857600
```

新增的两项参数默认均为 0，可独立关闭。启用任一项时，单文件轮转阈值 `maxBytes` 和归档数量 `backupCount` 都须大于 0。保留天数按归档文件的修改时间计算，每天为 24 小时。

## 清理边界

沿用现有轮转入口，无定时扫描。轮转时先按备份数量腾出位置，再清理过期归档。若活动日志与归档合计仍超限，从最旧的归档开始释放空间。触发轮转的记录在轮转之后写入，因此写入后再次核对总量。两个轮转点之间可能暂时超限。即使单条记录超过预算，也保留活动文件。

只管理同一日志路径的 `.1.gz` 至 `.backupCount.gz` 编号槽位。缩减数量后，超出新编号范围的旧文件需单独确认归属，避免清理日期命名的备份。遇到目录或符号链接占用槽位时继续写入活动文件。策略不涉及审计日志或其他模块的日志。

## 回归验证

在 foundation 下执行 `python -m pytest tests/unit_tests/test_log.py`。覆盖 YAML 加载、保留天数、总容量、两项条件同时启用、旧配置、非归档文件、无效参数和触发轮转的记录。测试均使用临时目录。

---
id: B_20261229_1728_daily-managed-memory-health
title: 每日测试在受管 Memory 首次发布前等待业务就绪而超时
type: B
author: robin1217
author_email: chenruikai@huawei.com
modules: [deploy/jiuwenswarm-ee-daily-test]
files:
  - deploy/jiuwenswarm-ee-daily-test/lib/health_check.sh
  - deploy/jiuwenswarm-ee-daily-test/tests/test_health_check.py
  - deploy/jiuwenswarm-ee-daily-test/web/manager_config.mjs
  - deploy/jiuwenswarm-ee-daily-test/web/lib/selectors.mjs
  - deploy/jiuwenswarm-ee-daily-test/web/tests/memory_config.test.mjs
  - deploy/jiuwenswarm-ee-daily-test/README.md
designs: [D-20261223-1018-pod-level-config-delivery]
---

# 每日测试在受管 Memory 首次发布前等待业务就绪而超时

## 现象与根因

在 `9c33c142` 上用模拟的 Pod 列表复现。受管 Memory 处于 `0/1 Running`，其余 Pod 已就绪，旧版第 4 步持续等待直至超时。按[配置下发设计](../../designs/active/D-20261223-1018-pod-level-config-delivery/design.md)，首次发布前控制端口 8138 可用即可接收配置，业务端口 8137 此时可以尚未就绪。`deploy_handler.sh` 已跳过受管 Memory 的业务就绪等待，随后执行的每日测试却在管理台配置前再次要求所有容器 Ready。

## 修复与边界

第 4 步每轮从一份 Pod JSON 按名称核对容器定义和状态。仅当 Pod 带有 `app=jiuwenswarm-agent-memory` 标签、处于 Running 且未进入删除流程，容器 `agent-memory` 显式配置了非空 `AGENT_RUNTIME_URL`、`started=true` 且 `state.running.startedAt` 非空时，才允许该容器暂未 Ready。历史重启只告警，其他容器仍需 Ready。空值和 `null` 均不满足受管模式判据。

第 6 步在集群向导完成后进入目标集群的记忆配置。首次发布选择抽取模型 `jiuwenswarm-model`，预览变更并确认下发。重跑沿用已有版本。脚本核对同一版本的生效状态、页面「全部已生效」和所有 Memory Pod Ready，随后保存截图。未部署或独立模式跳过，查询 Pod 失败则中止。正式部署与 Memory 自身的就绪条件保持不变。

面板每 15 秒自动轮询，发布后也会立即刷新。脚本只接受本次操作开始后发出的匹配请求的响应，避免旧响应被误判为版本替换。表单操作与预览共用独立的 30 秒，状态生效后另给页面 5 秒渲染。网关返回非 JSON 时保留失败动作和 HTTP 状态码。

模型工作簿没有向量模板，首发布沿用部署默认向量模型。若目标环境无法确认向量索引基线，预览会报告 `MEMORY_BASELINE_UNKNOWN` 并停止。具体流程见[每日测试说明](../../../../deploy/jiuwenswarm-ee-daily-test/README.md)。

## 回归证据

初次修复时，以正式 StatefulSet 模板构造 Pod，替换 `kubectl` 与等待命令，运行 `bash lib/health_check.sh`。空列表、启动探针未通过、其他 Pod 未就绪依次阻塞，其他 Pod 就绪后通过。模拟配置生效后重跑及不部署 Memory 均按普通就绪处理。共 6 轮、6 次列表请求。

在 `075dc41a` 上复现了旧轮询响应误报版本替换、两个等待窗口末尾只剩 1 毫秒、HTML 502 错误丢失状态码和空值触发 `AttributeError`。修复后在 `deploy/jiuwenswarm-ee-daily-test/` 下验证以下用例。

- `python3 -m pytest -q tests/test_health_check.py` 的 22 个用例通过。覆盖启动探针、运行时间、重启、边车、空值和查询失败等情况。
- `node --test web/tests/memory_config.test.mjs` 的 11 个用例通过。在无头 Chrome 中加载真实记忆配置面板，模拟管理接口和 `kubectl`，覆盖首发布、幂等重跑、轮询乱序、临界超时、网关错误、基线拒绝、真实版本替换、发布失败及 Ready 验收失败。

未在真实 Kubernetes 集群执行首发布或验证记忆读写、向量检索。变更探针、容器标识、面板交互或下发接口时需重跑相应用例。

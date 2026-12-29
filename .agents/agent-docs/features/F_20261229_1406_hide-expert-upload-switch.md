---
id: F_20261229_1406_hide-expert-upload-switch
title: v0.1.0 隐藏本地专家包上传开关
type: F
author: whds5279
author_email: 2755136018@qq.com
modules: [manager]
files:
  - applications/manager/manager_web/src/pages/templates/AgentTemplateModal.tsx
  - applications/manager/manager_web/tests/agentTemplateExpertUpload.test.mjs
  - applications/manager/manager_server/src/manager_server/core/user_console/services.py
  - applications/manager/manager_server/tests/unit_tests/test_user_console_group_authorization.py
  - docs/jiuwenswarm-ee/zh/开发文档/设计文档/专家包设计.md
  - docs/jiuwenswarm-ee/zh/开发文档/接口文档/用户面接口文档.md
  - docs/jiuwenswarm-ee/zh/开发文档/接口文档/gateway对接用户面接口文档.md
designs: []
design_note: 发布分支上隐藏管理面表单入口的局部改动，无独立设计。
---

# v0.1.0 隐藏本地专家包上传开关

## 关联依据

- 日期：2026-12-29。
- 分支：`release/v0.1.0_enterprise`，基线 `bb492b54`。
- 范围：v0.1.0 暂不转测企业版专家自建与上传。

## 实现与决策

- `AgentTemplateModal.tsx` 用 `UPLOAD_LOCAL_EXPERT_VISIBLE = false` 隐藏「允许上传本地专家包」，不计入可选能力数量，保存模板时把 `upload_local_expert` 写为 `false`。
- `user_console/services.py` 用 `_LOCAL_EXPERT_UPLOAD_ENABLED = False` 让上下文字段 `allow_local_expert_upload` 固定返回 `false`。Gateway 查询该字段校验 `assets.stage_url` 和 `assets.import`，因此无需修改 Gateway 即可拒绝上传。
- 共享视图列 `upload_local_expert` 保持不变，避免影响用户面 Web 后端对视图列的读取。用户面 Web 后端同步固定该字段。
- `专家包设计.md` 第 3.4 节、`用户面接口文档.md` 第 4.1 节和 `gateway对接用户面接口文档.md` 第 12.12 节补充本版本状态。
- 用户面 Web 同步隐藏专家创建入口，见 jiuwenswarm `F_20261229_1406_hide-enterprise-expert-create`。

## 验证

- 环境：Windows、Node 18.20.8，目录 `applications/manager/manager_web`。
- `node --test tests/*.test.mjs`：227 条，226 通过。新增用例确认开关未渲染、计数不变，且原先为 `true` 的值保存为 `false`。
- 失败用例为 `serviceConfigExportImport.test.mjs` 的 `initContainer` 往返测试，与本次改动无关。
- `applications/manager/manager_server` 下 `.venv/Scripts/python.exe -m pytest tests/unit_tests/test_user_console_group_authorization.py -q`：16 条通过，覆盖模板开启 `upload_local_expert` 时上下文字段仍为 `false`。
- 未在部署环境验证。

## 遗留

- 恢复上传时需同时放开 Manager Server、管理面表单和用户面 Web 后端的三处代码开关。
- 专家表单创建、编辑、删除接口不受该字段控制，仍可直接调用。

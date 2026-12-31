// UI 选择器集中点
// 首跑后若有点击不到的情况，对照 logs/*.png 截图改这里即可（无需改主流程）。
// 文案尽量用正则/中英兼容，便于在不同语言/版本下命中。

// ---- 登录 ----
export const login = {
  userField: /用户名|账号|username|account|user/i,
  passField: /密码|password|passwd/i,
  submit: /登\s*录|登\s*入|sign\s*in|log\s*in/i,
};

// ---- 通用 ----
export const common = {
  newBtn: /新\s*建|新\s*增|添\s*加|create|add|new/i,
  confirm: /确\s*定|确\s*认|submit|save|保存|ok/i,
  next: /下\s*一\s*步|next|continue/i,
  finish: /完\s*成|提\s*交|finish|submit|done/i,
  search: /搜\s*索|search|查询/i,
  delete: /删\s*除|remove|delete/i,
};

// ---- 6.1 组织管理 ----
// 左导航：组织；新建按钮：+ 新建组织；表单字段 label：组织 ID(可留空) + 显示名*
export const org = {
  nav: /^组织$/,                 // 精确匹配"组织"，避免误命中"组织管理"等
  newBtn: /\+?\s*新建组织/,
  // 表单字段用 label 关联（无 placeholder）
  idField: /组织\s*ID/,
  nameField: /显示名/,
  saveBtn: /保存/,
  addUser: /添加\s*成员|添加\s*用户|add\s*member|add\s*user/i,
  userField: /用户名|账号|username|user/i,
  memberTab: /成员/,
};

// ---- 6.2 导入模型 ----
// 左导航：模型；列表页按钮：导入 / + 新建模型
export const model = {
  nav: /^模型$/,
  importBtn: /^导入$/,
  fileInput: 'input[type="file"]',
  confirmImport: /确\s*定|确\s*认|开始\s*导入|confirm|import|ok|下一步|完成/i,
};

// ---- 6.3 Agent 模板 ----
// 左导航：Agent模板；新建按钮：+ 新建 Agent模板
export const agentTemplate = {
  nav: /Agent\s*模板/,
  newBtn: /\+?\s*新建\s*Agent\s*模板/,
  nameField: /模板\s*名\s*称|名称|name/i,
  modelSelect: /关联\s*模型|模型|model/i,
  saveBtn: /保存|确定|提交/i,
};

// ---- 6.4 集群创建向导 ----
// 左导航：集群管理；新建按钮：+ 新建集群
export const cluster = {
  nav: /^(集群管理|Cluster Management)$/i,
  workspace: /^(配置工作台|Configuration workspace)$/i,
  createBtn: /\+?\s*新建\s*集群/,
  nameField: /集群\s*名\s*称|名称|name/i,
  step1AccessService: /接入\s*服务|连接\s*已有\s*服务|access\s*service|connect\s*exist/i,
  namespaceField: /服务\s*部署\s*命名\s*空间|命名\s*空间|namespace/i,
  step2Admission: /集群\s*准入|admission/i,
  addOrg: /添加\s*组织|添加\s*准入|add\s*org/i,
  step3Runtime: /运行\s*资源|runtime\s*resource/i,
  addRuntime: /添加\s*运行\s*时\s*模板|添加\s*运行\s*资源|add\s*runtime/i,
  step4Agent: /Agent\s*绑\s*定|智能体\s*绑定|agent\s*bind/i,
  addAgent: /添加\s*Agent|绑定\s*Agent|add\s*agent/i,
  lastStep: /检查和下发配置|Check and deploy config/i,
};

export const version = {
  publishBtn: /^(发布版本|Publish version)$/i,
  confirmPublish: /^(确认发布|Confirm publish)$/i,
  saveBtn: /^(保存|Save)$/i,
  deployBtn: /^(下发配置|Deploy config)$/i,
  confirmDeploy: /^(确认下发|Confirm deploy)$/i,
  createAndDeploy: /^(新建版本并下发|Create a version and deploy)$/i,
  deployExisting: /^(下发已有版本|Deploy an existing version)$/i,
  unpublished: /未发布|Unpublished/i,
  none: /^(无|None|—|-|–)$/i,
  cancel: /^(取消|Cancel)$/i,
};

export const memory = {
  nav: /^(记忆配置|Memory configuration)$/i,
  form: /^(表单视图|Form)$/i,
  llmSelect: 'select[aria-label="记忆抽取模型"], select[aria-label="Extraction LLM"]',
  previewBtn: /^(预览变更|Preview changes)$/i,
  confirmPublishBtn: /^(保存|Save)$/i,
  refreshBtn: /^(刷新|Refresh)$/i,
  allApplied: /全部已生效|All applied/i,
};

// ---- 7 用户面聊天 ----
export const chat = {
  input: /输入|消息|问\s*题|message|input|send/i,
  sendBtn: /发\s*送|send|提交|submit/i,
  // 助手回复区
  assistant: /assistant|助手|回复/i,
};

# Manager 技能源文件

本目录保存 Manager 搜索技能源所需的 SPI SDK 和扩展包。`sdk/` 会加入 `sys.path`，启动时扫描 `extensions/` 中带 `extension.py` 的子目录。

```text
skill_source/
  sdk/
    e2a/types.py
    agent_gateway/extensions/types.py
    agent_gateway/extensions/sdk/
      __init__.py
      base.py
      skill_source.py
      _response_body.py
    jiuwenswarm/common/edition.py
    jiuwenswarm/extensions/sdk/
      __init__.py
      skill_source.py
  extensions/
    swarm_skill_hub/  # 从 jiuwenswarm 原样拷贝
```

`sdk/` 包路径上的其余 `__init__.py` 为空文件，只为保住现用 import 名。不要从源仓覆盖这些空 `__init__.py`，源仓版本会拉起完整运行时。

手动同步时只覆盖上面列出的源文件：

- `e2a/types.py` → `sdk/e2a/types.py`
- `agent-gateway` 的 `extensions/types.py`、`extensions/sdk/{__init__,base,skill_source,_response_body}.py` → `sdk/agent_gateway/...`
- `jiuwenswarm` 的 `extensions/sdk/{__init__,skill_source}.py`、`common/edition.py` → `sdk/jiuwenswarm/...`
- `jiuwenswarm/extensions/swarm_skill_hub/` → `extensions/swarm_skill_hub/`

Manager 只调用 `search`。自定义扩展放在 `extensions/` 下，或通过可选的 `MANAGER_SKILL_SOURCE_EXTENSION_DIRS` 追加搜索目录。

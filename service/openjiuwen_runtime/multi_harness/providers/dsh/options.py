"""DSH CLI 适配器的配置与命令行拼装。

和 Codex / Claude Code 一样，这一层是"不可压缩的核心差异"：DSH CLI 的参数、配置来源、
环境变量名都和另外两个不同，必须各写一份。

命令行形态（已验证 DSH 0.2.2-rc.5）:

    # prompt 走 stdin（dsh --profile headless 的 task 位置参数可用 `-` 读 stdin）
    echo "<prompt>" | dsh --profile headless --json \\
                   --permission-mode <mode> --approval-policy <policy> \\
                   [--session-id <id>] [--add-dir <dir>]...

    # 续跑：--session-id <id>（不是子命令，是参数）

    # 第三方端点：DSH 认 DEEPSEEK_API_KEY + DEEPSEEK_BASE_URL 环境变量
    # （比 codex 友好——codex 不认 OPENAI_BASE_URL，必须走 config.toml）。
    # 模型名靠 cordis.patch.yml 覆盖 agent-default-model 的 config.model。

关键差异（与 codex 对照）:

- **一次性进程**：和 codex exec 一样，每轮跑完退出。续跑靠 ``--session-id <id>``。
- **prompt 走 stdin**：非 TTY 下 dsh headless 从 stdin 读 task（用 `-` 或省略位置参数）。
- **无 stdin 控制通道**：dsh headless 不接收 stdin 上的控制帧。审批用 ``--approval-policy``
  配置控制；中断只能 terminate 进程。
- **配置覆盖靠 cordis.patch.yml**：DSH 的配置是 Cordis 的 plugin 系统，用
  ``profiles/headless/cordis.patch.yml`` 覆盖 plugin 的 config。harness 管理临时
  DSH_HOME 时主要配 model。
- **session_id 由 DSH 生成**：新会话时不传 ``--session-id``，从首个 ``session`` 事件取。
  续跑时传 checkpoint 里的 session_id。
- **第三方端点走环境变量**：DSH 认 ``DEEPSEEK_API_KEY`` + ``DEEPSEEK_BASE_URL``。
  比 codex 简单——不用写 config.toml 的 ``[model_providers.<id>]``。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from ...contract.errors import ProtocolError
from ...contract.protocol import ModelChoice
from ..env import inheritable_env

__all__ = [
    "DshConfig",
    "PERMISSION_MODES",
    "APPROVAL_POLICIES",
    "build_argv",
    "build_cordis_patch",
    "build_env",
    "config_from_choice",
]

#: 已验证的 permission-mode 取值（dsh --profile headless --help）。
PERMISSION_MODES = ("read-only", "workspace-write", "danger-full-access")

#: 已验证的 approval-policy 取值（choices: "ask", "never"）。
#: headless 模式下 ``never`` 是唯一不阻塞的取值——dsh exec 无交互审批通道。
APPROVAL_POLICIES = ("ask", "never")


@dataclass(frozen=True, slots=True)
class DshConfig:
    """DSH CLI 的私有配置。

    和 :class:`~.codex.options.CodexConfig` 一样，宿主不直接填这些字段——宿主给的是
    抽象的 :class:`ModelChoice`，由 :meth:`~.provider.DshProvider.model_config` 翻译过来。

    Attributes:
        cli_path: 可执行文件路径或名字。
        model: 模型名。覆盖 cordis.patch.yml 里 agent-default-model 的 config.model。
        api_base / api_key: 外部端点。DSH 认 ``DEEPSEEK_BASE_URL`` / ``DEEPSEEK_API_KEY``
            环境变量。见 :func:`build_env`。
        permission_mode: 权限级别。*默认 ``workspace-write``*。
        approval_policy: 审批策略。*默认 ``never``*：headless 模式下不审批。
        add_dirs: 额外可写目录。
        ignore_user_config: 是否跳过 ``~/.dsh``。默认 True。企业形态下配置只应来自宿主。
            认证仍用 DSH_HOME。
        max_line_bytes: NDJSON 单行上限。
        max_tokens: DSH ``llm-deepseek`` plugin 的 per-request 输出 token 上限。
            DSH 默认 256000（``dsh-llm-deepseek/src/defaults.ts`` 的
            ``DEFAULT_MAX_TOKENS``），这对 DeepSeek 自家模型 OK，但接第三方模型时
            常超端点上限（如 GLM-5.2 的 131072）。非空时写进 cordis.patch.yml 的
            ``llm-deepseek.config.maxTokens``。**默认 None：不覆盖，用 DSH 默认值**。
            接 GLM 等第三方模型时宿主应显式配。
        extra_args: 逃生舱，直接追加到命令行末尾。
        env: 追加给子进程的环境变量。
    """

    cli_path: str = "dsh"
    model: str | None = None
    api_base: str | None = None
    api_key: str | None = None
    permission_mode: str = "workspace-write"
    approval_policy: str = "never"
    add_dirs: tuple[str, ...] = ()
    ignore_user_config: bool = True
    max_line_bytes: int | None = None
    max_tokens: int | None = None
    extra_args: tuple[str, ...] = ()
    env: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.cli_path.strip():
            raise ProtocolError("dsh: cli_path must be non-empty")
        if self.permission_mode not in PERMISSION_MODES:
            raise ProtocolError(
                f"dsh: permission_mode must be one of {PERMISSION_MODES}, "
                f"got {self.permission_mode!r}"
            )
        if self.approval_policy not in APPROVAL_POLICIES:
            raise ProtocolError(
                f"dsh: approval_policy must be one of {APPROVAL_POLICIES}, "
                f"got {self.approval_policy!r}"
            )
        if self.max_tokens is not None and self.max_tokens <= 0:
            raise ProtocolError(
                f"dsh: max_tokens must be a positive integer, got {self.max_tokens}"
            )

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> "DshConfig":
        """从配置字典型构，未知键直接报错。

        不静默保留未知键：拼错一个 ``permission_mode`` 而遭默认丢掉，会表现成
        "配了沙箱但没生效"这种极难排查的问题。
        """
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        unknown = sorted(set(data) - known)
        if unknown:
            raise ProtocolError(f"dsh: unknown config keys: {', '.join(unknown)}")
        payload = dict(data)
        for key in ("add_dirs", "extra_args"):
            if key in payload and payload[key] is not None:
                payload[key] = tuple(payload[key])
        return cls(**payload)


def build_argv(
    config: DshConfig,
    *,
    resume_session_id: str | None = None,
    cwd: str | None = None,
    dsh_home_managed: bool = False,
    extra_add_dirs: tuple[str, ...] = (),
) -> list[str]:
    """拼出完整命令行（**不含 prompt**——prompt 走 stdin）。

    已验证（DSH 0.2.2-rc.5）的关键行为：

    1. **prompt 走 stdin**：非 TTY 下 dsh headless 用 `-` 或省略位置参数，从 stdin
       读 task。
    2. **--session-id 续跑**：续跑时传 ``--session-id <id>``（不是子命令）。
       新会话时不传，DSH 自己生成 ``session-<uuid>``。

    Args:
        resume_session_id: 续跑目标。非空时用 ``--session-id``。
        cwd: 工作目录。DSH 没有 ``-C`` 选项，靠 ``create_subprocess_exec`` 的 cwd 参数
            控制（harness 层处理，这里不拼进命令行）。
        dsh_home_managed: harness 是否自己管 DSH_HOME。True 时 cordis.patch.yml 已配好
            model，不需要重复。
        extra_add_dirs: 按会话追加的可写目录（如 task outputs/），追加在
            ``config.add_dirs`` 之后。
    """
    argv: list[str] = [config.cli_path, "--profile", "headless", "--json"]

    if resume_session_id:
        argv += ["--session-id", resume_session_id]

    argv += ["--permission-mode", config.permission_mode]
    argv += ["--approval-policy", config.approval_policy]

    for directory in config.add_dirs:
        argv += ["--add-dir", directory]
    for directory in extra_add_dirs:
        argv += ["--add-dir", directory]

    argv += list(config.extra_args)
    return argv


def build_cordis_patch(config: DshConfig, *, system_prompt: str = "") -> str:
    """生成 ``profiles/headless/cordis.patch.yml`` 内容。

    已验证（DSH 0.2.2-rc.5）：DSH 默认 provider 是 ``deepseek-official``，默认 model
    是 ``deepseek-flash``。接第三方模型（如 GLM-5.2）必须覆盖 ``agent-default-model``
    的 ``config.model``。

    provider 保持 ``deepseek-official``——这个 provider 认 ``DEEPSEEK_API_KEY`` +
    ``DEEPSEEK_BASE_URL`` 环境变量（见 :func:`build_env`），正好用来接第三方端点。

    格式是 Cordis 的 plugin patch：一个 YAML 列表，每个元素有 ``id`` 和 ``config``。

    ``max_tokens`` 处理：DSH 的 ``dsh-llm-deepseek`` plugin 默认 ``max_tokens=256000``
    （``src/defaults.ts`` 的 ``DEFAULT_MAX_TOKENS``），这对 DeepSeek 自家模型 OK，但
    接第三方模型时常超端点上限——如 GLM-5.2 的 131072。非空时写进 ``llm-deepseek``
    的 ``config.maxTokens`` 覆盖默认值。

    ``system_prompt`` 处理：DSH headless 没有 system prompt 命令行参数（prompt 走
    stdin）。已验证（dump-config-schema）：``system-prompt`` plugin 有 ``personaPrefix``
    字段，非空时写进 ``system-prompt.config.personaPrefix`` 作为人设前缀注入。

    已验证的字段路径（dump-config + 实测）:

    - ``agent-default-model.config.provider/model``：模型选择
    - ``llm-deepseek.config.maxTokens``：per-request 输出 token 上限
    - ``system-prompt.config.personaPrefix``：人设前缀（注入系统提示）
    """
    lines: list[str] = ["- id: agent-default-model", "  config:", "    provider: deepseek-official"]
    if config.model:
        lines.append(f"    model: {config.model}")
    # llm-deepseek 的 maxTokens 覆盖（接第三方模型时必配）
    if config.max_tokens is not None:
        lines.append("- id: llm-deepseek")
        lines.append("  config:")
        lines.append(f"    maxTokens: {config.max_tokens}")
    # system-prompt 的 personaPrefix 注入（DSH 无 system prompt 命令行参数）
    if system_prompt:
        # YAML 双引号字符串：转义反斜杠、双引号、换行
        prefix = (
            system_prompt
            .replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("\n", "\\n")
        )
        lines.append("- id: system-prompt")
        lines.append("  config:")
        lines.append(f'    personaPrefix: "{prefix}"')
    return "\n".join(lines) + "\n"


def build_env(
    config: DshConfig,
    context_env: Mapping[str, str],
    *,
    dsh_home: str | None = None,
) -> dict[str, str]:
    """拼子进程环境变量。

    和 codex 同构：

    1. **先去掉口令类变量**。宿主环境里带着整个平台的口令，不该交给自己会跑命令的子进程。
       只留这家调模型用的 ``OPENAI_API_KEY`` 和 ``DEEPSEEK_API_KEY``，规则见
       :func:`..env.inheritable_env`。
    2. **剥掉继承来的自家前缀变量**（``DSH_``）。宿主本身可能就跑在 dsh 里
       （开发机上很常见），继承下去会让子进程误以为自己是嵌套会话。
       **注意**：``DSH_HOME`` 也在剥掉之列——harness 用 ``dsh_home`` 参数
       显式注入自己管理的值，而不是继承宿主的。
    3. **API key + base URL 注入**：DSH 认 ``DEEPSEEK_API_KEY`` + ``DEEPSEEK_BASE_URL``。
       Secret 注入的 ``OPENAI_API_KEY``（和 codex/claudecode 对齐）在这里映射到
       ``DEEPSEEK_API_KEY``。base URL 从 ``config.api_base`` 来。
    4. 子进程读不到宿主进程的 ``os.environ`` 更新，所以每次都现取。

    Args:
        dsh_home: harness 管理的临时 DSH_HOME 路径。非空时注入 ``DSH_HOME``
            环境变量。None 时不设（dsh 用默认 ``~/.dsh``）。
    """
    env: dict[str, str] = {
        k: v
        for k, v in inheritable_env(keep=("OPENAI_API_KEY", "DEEPSEEK_API_KEY")).items()
        if not k.startswith("DSH_")
    }
    env.update(config.env)
    env.update(context_env)
    # API key: config.api_key 优先，否则从 Secret 注入的 OPENAI_API_KEY 映射
    if config.api_key:
        env["DEEPSEEK_API_KEY"] = config.api_key
    elif env.get("OPENAI_API_KEY"):
        env["DEEPSEEK_API_KEY"] = env["OPENAI_API_KEY"]
    # Base URL: 从 config.api_base 来
    if config.api_base:
        env["DEEPSEEK_BASE_URL"] = config.api_base
    if dsh_home:
        env["DSH_HOME"] = dsh_home
    return env


def config_from_choice(choice: ModelChoice) -> dict[str, Any]:
    """把宿主的抽象模型选择翻成本家私有字段。

    宿主永远不知道 ``api_base`` 在这味药要变成哪个环境变量、``effort`` 要变成哪个
    配置项——这层接口是整套设计里最值钱的解耦。

    ``max_tokens`` 不在这里翻译：它是 DSH 特有的兼容性配置（第三方模型的输出上限），
    不是宿主抽象模型选择的一部分。宿主应在 provider options（``MULTI_HARNESS_PROVIDER_OPTIONS``）
    里显式配。
    """
    out: dict[str, Any] = {}
    if choice.model:
        out["model"] = choice.model
    if choice.api_base:
        out["api_base"] = choice.api_base
    if choice.api_key:
        out["api_key"] = choice.api_key
    return out

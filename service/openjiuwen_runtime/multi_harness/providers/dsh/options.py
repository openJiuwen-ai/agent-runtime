"""Configuration for the DSH ACP provider and its isolated runtime."""
from __future__ import annotations

from dataclasses import dataclass, field, fields
from typing import Any, Mapping

from ...contract.errors import ProtocolError
from ...contract.protocol import ModelChoice
from ..env import inheritable_env


@dataclass(frozen=True)
class DshConfig:
    profile: str = 'acp'
    model: str | None = None
    api_base: str | None = None
    api_key: str | None = None
    permission_mode: str = 'workspace-write'
    add_dirs: tuple[str, ...] = ()
    ignore_user_config: bool = True
    max_tokens: int | None = None
    initialize_timeout_seconds: float = 30.0
    request_timeout_seconds: float | None = None
    shutdown_timeout_seconds: float = 15.0
    cancel_timeout_seconds: float = 15.0
    env: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self):
        # Accept the old deployment setting during migration; transport is ACP.
        if self.profile == 'sdk-minimal':
            object.__setattr__(self, 'profile', 'acp')
        if self.profile != 'acp':
            raise ProtocolError('dsh: profile must be acp')
        if self.permission_mode not in ('read-only', 'workspace-write', 'danger-full-access'):
            raise ProtocolError('dsh: invalid permission_mode')
        if self.max_tokens is not None and self.max_tokens <= 0:
            raise ProtocolError('dsh: max_tokens must be positive')
        for name in ('initialize_timeout_seconds', 'shutdown_timeout_seconds', 'cancel_timeout_seconds'):
            if getattr(self, name) <= 0:
                raise ProtocolError(f'dsh: {name} must be positive')
        if self.request_timeout_seconds is not None and self.request_timeout_seconds <= 0:
            raise ProtocolError('dsh: request_timeout_seconds must be positive')

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> DshConfig:
        unknown = set(data) - {f.name for f in fields(cls)}
        if unknown:
            raise ProtocolError(f'dsh: unknown config keys: {sorted(unknown)}')
        payload = dict(data)
        payload['add_dirs'] = tuple(payload.get('add_dirs') or ())
        return cls(**payload)


def build_env(config: DshConfig, context_env: Mapping[str, str], *, dsh_home: str | None = None) -> dict[str, str]:
    env = {k: v for k, v in inheritable_env(keep=('OPENAI_API_KEY', 'DEEPSEEK_API_KEY')).items()
           if not k.startswith('DSH_')}
    env.update(config.env)
    env.update(context_env)
    key = config.api_key or env.get('OPENAI_API_KEY') or env.get('DEEPSEEK_API_KEY')
    if key:
        env['DEEPSEEK_API_KEY'] = key
    if config.api_base:
        env['DEEPSEEK_BASE_URL'] = config.api_base
    if dsh_home:
        env['DSH_HOME'] = dsh_home
    return env


def config_from_choice(choice: ModelChoice) -> dict[str, Any]:
    return {name: getattr(choice, name) for name in ('model', 'api_base', 'api_key')
            if getattr(choice, name)}

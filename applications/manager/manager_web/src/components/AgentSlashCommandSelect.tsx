import { useCallback, useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  AGENT_SLASH_COMMAND_CATALOG,
  formatAgentSlashCommandsSummary,
  getAgentSlashCommandCheckState,
  toggleAgentSlashCommand,
  toggleAgentSlashCommandArg,
  type AgentSlashCommandCheckState,
  type AgentSlashCommandDefinition,
  type AgentSlashCommandI18nText,
  type AgentSlashCommandSelection,
} from '../utils/agentSlashCommands';

interface AgentSlashCommandSelectProps {
  label: string;
  value: AgentSlashCommandSelection;
  onChange: (next: AgentSlashCommandSelection) => void;
  disabled?: boolean;
  catalog?: readonly AgentSlashCommandDefinition[];
}

function SelectChevron({ open = false }: { open?: boolean }) {
  return (
    <svg
      className={`h-4 w-4 shrink-0 text-muted transition-transform ${open ? 'rotate-180' : ''}`}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={2}
      aria-hidden
    >
      <path strokeLinecap="round" strokeLinejoin="round" d="M6 9l6 6 6-6" />
    </svg>
  );
}

function CheckIcon({ state }: { state: AgentSlashCommandCheckState }) {
  if (state === 'checked') {
    return (
      <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={2.2} strokeLinecap="round" strokeLinejoin="round" aria-hidden>
        <path d="M3.2 8.4l3 3 6.6-6.8" />
      </svg>
    );
  }
  if (state === 'indeterminate') {
    return (
      <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={2.4} strokeLinecap="round" aria-hidden>
        <path d="M3.5 8h9" />
      </svg>
    );
  }
  return null;
}

function localizedText(text: AgentSlashCommandI18nText, language: string | undefined): string {
  const isZh = (language ?? 'zh').toLowerCase().startsWith('zh');
  return isZh ? (text.zh || text.en) : (text.en || text.zh);
}

export function AgentSlashCommandSelect({
  label,
  value,
  onChange,
  disabled = false,
  catalog = AGENT_SLASH_COMMAND_CATALOG,
}: AgentSlashCommandSelectProps) {
  const { t, i18n } = useTranslation();
  const triggerRef = useRef<HTMLButtonElement>(null);
  const [popoverEl, setPopoverEl] = useState<HTMLDivElement | null>(null);
  const [open, setOpen] = useState(false);
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});

  const positionPopover = useCallback(() => {
    const trigger = triggerRef.current;
    const el = popoverEl;
    if (!trigger || !el) return;
    if (typeof trigger.getBoundingClientRect !== 'function' || !el.style) return;
    const r = trigger.getBoundingClientRect();
    const maxH = 320;
    const spaceBelow = window.innerHeight - r.bottom;
    const openUp = spaceBelow < Math.min(maxH, 180) && r.top > spaceBelow;
    // 与触发器同宽，并限制不超过视口，避免长命令摘要把菜单撑出对话框
    const width = Math.max(0, Math.min(r.width, window.innerWidth - r.left - 16));
    el.style.inset = 'auto';
    el.style.margin = '0';
    el.style.left = `${r.left}px`;
    el.style.width = `${width}px`;
    el.style.maxWidth = `${width}px`;
    el.style.maxHeight = `${maxH}px`;
    if (openUp) {
      el.style.bottom = `${window.innerHeight - r.top + 4}px`;
      el.style.top = 'auto';
    } else {
      el.style.top = `${r.bottom + 4}px`;
      el.style.bottom = 'auto';
    }
  }, [popoverEl]);

  const close = useCallback(() => {
    const el = popoverEl;
    if (el && typeof el.hidePopover === 'function') {
      try {
        el.hidePopover();
      } catch {
        /* already closed */
      }
    }
    setOpen(false);
  }, [popoverEl]);

  const toggleOpen = () => {
    if (disabled) return;
    const el = popoverEl;
    if (el && typeof el.showPopover === 'function') {
      if (open) close();
      else {
        positionPopover();
        try {
          el.showPopover();
        } catch {
          /* fall through to state-driven open */
        }
        setOpen(true);
      }
      return;
    }
    setOpen((v) => !v);
  };

  useEffect(() => {
    if (popoverEl && typeof popoverEl.setAttribute === 'function' && 'showPopover' in popoverEl) {
      popoverEl.setAttribute('popover', 'manual');
    }
  }, [popoverEl]);

  useEffect(() => {
    if (!open) return;
    positionPopover();
  }, [open, expanded, positionPopover]);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      const target = e.target as Node;
      if (triggerRef.current?.contains?.(target) || popoverEl?.contains?.(target)) return;
      close();
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') close();
    };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    window.addEventListener('resize', positionPopover);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey);
      window.removeEventListener('resize', positionPopover);
    };
  }, [open, close, positionPopover, popoverEl]);

  const summary = formatAgentSlashCommandsSummary(value, catalog);
  const hasSelection = summary.length > 0;

  const toggleExpanded = (commandName: string) => {
    setExpanded((prev) => ({ ...prev, [commandName]: !prev[commandName] }));
  };

  return (
    <div className="relative w-full min-w-0 max-w-full" data-testid="agent-slash-command-select">
      <button
        ref={triggerRef}
        type="button"
        className="select agent-slash-command__trigger flex h-10 w-full min-w-0 max-w-full cursor-pointer items-center justify-between gap-2 overflow-hidden pr-3 text-left"
        onClick={toggleOpen}
        aria-expanded={open}
        aria-label={label}
        disabled={disabled}
        data-testid="agent-slash-commands-trigger"
      >
        <span
          className={`min-w-0 flex-1 overflow-hidden text-ellipsis whitespace-nowrap ${hasSelection ? '' : 'text-muted'}`}
          title={hasSelection ? summary : undefined}
        >
          {hasSelection ? summary : t('policies.templateRef.none')}
        </span>
        <SelectChevron open={open} />
      </button>
      <div
        ref={setPopoverEl}
        className="dropdown-menu-surface fixed z-[80] max-h-80 w-full min-w-0 overflow-x-hidden overflow-y-auto"
        data-testid="agent-slash-commands-panel"
      >
        <div className="slash-command-list">
          {catalog.map((command) => {
            const state = getAgentSlashCommandCheckState(command, value);
            const hasArgs = command.args.length > 0;
            const isExpanded = hasArgs && !!expanded[command.name];
            const selectedArgs = new Set(value[command.name] ?? []);
            const selectedCount = command.args.filter((arg) => selectedArgs.has(arg.name)).length;
            const description = localizedText(command.description_i18n, i18n.language);

            return (
              <div key={command.name} className="slash-command-item" data-testid={`slash-command-item-${command.name}`}>
                <div className="slash-command-row">
                  <button
                    type="button"
                    role="checkbox"
                    aria-checked={state === 'indeterminate' ? 'mixed' : state === 'checked'}
                    aria-label={`/${command.name}`}
                    className="slash-command-check"
                    data-testid={`slash-command-checkbox-${command.name}`}
                    disabled={disabled}
                    onClick={() => onChange(toggleAgentSlashCommand(value, command))}
                  >
                    <span className={`slash-command-checkbox is-${state}`} data-state={state} aria-hidden>
                      <CheckIcon state={state} />
                    </span>
                  </button>
                  <button
                    type="button"
                    className="slash-command-hit"
                    data-testid={`slash-command-row-${command.name}`}
                    disabled={disabled}
                    aria-expanded={hasArgs ? isExpanded : undefined}
                    onClick={() => {
                      if (hasArgs) toggleExpanded(command.name);
                      else onChange(toggleAgentSlashCommand(value, command));
                    }}
                  >
                    <span className="slash-command-copy">
                      <span className="slash-command-name-line">
                        <span className="slash-command-name">/{command.name}</span>
                        {state === 'indeterminate' && (
                          <span className="slash-command-count">{selectedCount}/{command.args.length}</span>
                        )}
                      </span>
                      <span className="slash-command-desc">{description}</span>
                    </span>
                  </button>
                  {hasArgs && (
                    <button
                      type="button"
                      className={`slash-command-arrow ${isExpanded ? 'is-open' : ''}`}
                      data-testid={`slash-command-expand-${command.name}`}
                      aria-expanded={isExpanded}
                      aria-label={t('agentTemplate.slashCommandToggleArgs')}
                      disabled={disabled}
                      onClick={() => toggleExpanded(command.name)}
                    >
                      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" aria-hidden>
                        <path d="M9 6l6 6-6 6" />
                      </svg>
                    </button>
                  )}
                </div>
                {hasArgs && isExpanded && (
                  <div
                    className="slash-command-args"
                    role="group"
                    aria-label={`${command.name} ${t('agentTemplate.slashCommandArgs')}`}
                    data-testid={`slash-command-args-${command.name}`}
                  >
                    <div className="slash-command-args__title">
                      <span>{t('agentTemplate.slashCommandArgs')}</span>
                      <code>/{command.name}</code>
                    </div>
                    {command.args.map((arg) => {
                      const checked = selectedArgs.has(arg.name);
                      const argState: AgentSlashCommandCheckState = checked ? 'checked' : 'unchecked';
                      return (
                        <button
                          key={arg.name}
                          type="button"
                          role="checkbox"
                          aria-checked={checked}
                          className="slash-command-arg"
                          data-testid={`slash-command-arg-${command.name}-${arg.name}`}
                          disabled={disabled}
                          onClick={() => onChange(toggleAgentSlashCommandArg(value, command, arg.name))}
                        >
                          <span className={`slash-command-checkbox is-${argState}`} data-state={argState} aria-hidden>
                            <CheckIcon state={argState} />
                          </span>
                          <span className="slash-command-arg-copy">
                            <span className="slash-command-arg-name">{arg.name}</span>
                            <span className="slash-command-arg-desc">
                              {localizedText(arg.description_i18n, i18n.language)}
                            </span>
                          </span>
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}

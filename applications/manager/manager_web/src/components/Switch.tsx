interface SwitchProps {
  checked: boolean;
  onChange: (checked: boolean) => void;
  disabled?: boolean;
  'aria-label'?: string;
}

/** 能力开关：用组件内联样式保证轨道可见（避免任意 Tailwind bg-[var(...)] 未命中时变成「看不见的按钮」）。 */
export function Switch({ checked, onChange, disabled, 'aria-label': ariaLabel }: SwitchProps) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={ariaLabel}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className="ui-switch"
      data-checked={checked ? 'true' : 'false'}
      style={{
        position: 'relative',
        display: 'inline-flex',
        height: 20,
        width: 36,
        flexShrink: 0,
        cursor: disabled ? 'not-allowed' : 'pointer',
        alignItems: 'center',
        borderRadius: 9999,
        border: '1px solid var(--border-strong, #a1a1aa)',
        background: checked ? 'var(--ok, #16a34a)' : 'var(--bg-muted, #e4e4e7)',
        opacity: disabled ? 0.5 : 1,
        padding: 0,
        transition: 'background-color 0.2s ease',
      }}
    >
      <span
        aria-hidden
        style={{
          display: 'block',
          height: 16,
          width: 16,
          transform: checked ? 'translateX(16px)' : 'translateX(2px)',
          borderRadius: 9999,
          background: '#fff',
          boxShadow: '0 1px 2px rgba(0,0,0,0.2)',
          transition: 'transform 0.2s ease',
        }}
      />
    </button>
  );
}

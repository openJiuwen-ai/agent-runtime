import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import type { AgentCapabilityTag } from '../utils/agentCapabilityTags';

interface CapabilityOverflowPopoverProps {
  capabilities: AgentCapabilityTag[];
  overflowCount: number;
  label: string;
  onClick: () => void;
}

const HIDE_DELAY_MS = 120;
const VIEWPORT_PAD = 8;

export function CapabilityOverflowPopover({
  capabilities,
  overflowCount,
  label,
  onClick,
}: CapabilityOverflowPopoverProps) {
  const [anchor, setAnchor] = useState<DOMRect | null>(null);
  const [open, setOpen] = useState(false);
  const hideTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const popoverRef = useRef<HTMLDivElement | null>(null);

  const clearHideTimer = () => {
    if (hideTimerRef.current !== null) {
      clearTimeout(hideTimerRef.current);
      hideTimerRef.current = null;
    }
  };

  const show = (rect: DOMRect) => {
    clearHideTimer();
    setAnchor(rect);
    setOpen(true);
  };

  const scheduleHide = () => {
    clearHideTimer();
    hideTimerRef.current = setTimeout(() => {
      setOpen(false);
      setAnchor(null);
      hideTimerRef.current = null;
    }, HIDE_DELAY_MS);
  };

  useEffect(() => () => clearHideTimer(), []);

  useLayoutEffect(() => {
    if (!open || !anchor || !popoverRef.current) return;
    const el = popoverRef.current;
    const width = el.offsetWidth;
    const height = el.offsetHeight;
    let left = anchor.left;
    left = Math.min(
      Math.max(VIEWPORT_PAD, left),
      window.innerWidth - width - VIEWPORT_PAD,
    );
    const spaceBelow = window.innerHeight - anchor.bottom - VIEWPORT_PAD;
    const openUp = spaceBelow < height + 6 && anchor.top > spaceBelow;
    el.style.left = `${left}px`;
    el.style.top = openUp
      ? `${Math.max(VIEWPORT_PAD, anchor.top - height - 6)}px`
      : `${anchor.bottom + 6}px`;
  }, [open, anchor, capabilities]);

  const popover =
    open && anchor ? (
      <div
        ref={popoverRef}
        className="agent-capability-overflow-popover"
        style={{ left: 0, top: anchor.bottom + 6 }}
        role="tooltip"
        aria-label={label}
        onMouseEnter={clearHideTimer}
        onMouseLeave={scheduleHide}
      >
        <div className="agent-capability-overflow-popover__title">{label}</div>
        <div className="agent-capability-overflow-popover__tags">
          {capabilities.map((capability) => (
            <span className="tag" key={capability.key}>{capability.text}</span>
          ))}
        </div>
      </div>
    ) : null;

  return (
    <>
      <button
        type="button"
        className="btn ghost sm"
        aria-label={label}
        aria-expanded={open}
        onClick={onClick}
        onMouseEnter={(e) => show(e.currentTarget.getBoundingClientRect())}
        onMouseLeave={scheduleHide}
        onFocus={(e) => show(e.currentTarget.getBoundingClientRect())}
        onBlur={scheduleHide}
      >
        +{overflowCount}
      </button>
      {popover ? createPortal(popover, document.body) : null}
    </>
  );
}

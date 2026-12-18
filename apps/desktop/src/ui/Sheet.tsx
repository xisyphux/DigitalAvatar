import { X } from "lucide-react";
import { useEffect, useRef, type ReactNode } from "react";

interface SheetProps {
  title: string;
  onClose(): void;
  children: ReactNode;
  footer?: ReactNode;
  className?: string;
}

/** Glass panel next to the sidebar (Esc / backdrop click closes; handled by the caller for Esc). */
export function Sheet({ title, onClose, children, footer, className }: SheetProps) {
  const panel = useRef<HTMLElement>(null);
  useEffect(() => {
    // Keep focus on a field the content autofocused (e.g. the search box).
    if (!panel.current?.contains(document.activeElement)) panel.current?.focus();
  }, []);
  return (
    <div className="sheet-layer">
      <div className="sheet-backdrop" onClick={onClose} />
      <section ref={panel} className={`sheet ${className ?? ""}`} role="dialog" aria-label={title} tabIndex={-1}>
        <header className="sheet-header">
          <h2>{title}</h2>
          <button type="button" className="icon-btn small" onClick={onClose} aria-label="关闭" title="关闭（Esc）">
            <X size={16} strokeWidth={2.4} />
          </button>
        </header>
        <div className="sheet-body">{children}</div>
        {footer}
      </section>
    </div>
  );
}

export function Group({ title, footer, children }: { title?: string; footer?: ReactNode; children: ReactNode }) {
  return (
    <div className="group-wrap">
      {title && <h3 className="group-title">{title}</h3>}
      <div className="group">{children}</div>
      {footer && <p className="group-footer">{footer}</p>}
    </div>
  );
}

export function Row({ label, children, htmlFor }: { label: string; children?: ReactNode; htmlFor?: string }) {
  return (
    <div className="row">
      {htmlFor ? (
        <label className="row-label" htmlFor={htmlFor}>
          {label}
        </label>
      ) : (
        <span className="row-label">{label}</span>
      )}
      {children}
    </div>
  );
}

export function Toggle({
  label,
  checked,
  disabled,
  onChange,
}: {
  label: string;
  checked: boolean;
  disabled?: boolean;
  onChange(checked: boolean): void;
}) {
  return (
    <label className={`row toggle-row${disabled ? " disabled" : ""}`}>
      <span className="row-label">{label}</span>
      <input
        type="checkbox"
        role="switch"
        className="switch"
        checked={checked}
        disabled={disabled}
        onChange={(e) => onChange(e.target.checked)}
      />
    </label>
  );
}

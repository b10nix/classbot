import React from 'react';
import { X } from 'lucide-react';
import { OmnitrixLogo } from './OmnitrixLogo';

export function HumanAvatar({
  size = 36,
  bg = '#ECECEF',
  ink = '#52525B',
  initials,
  anonymous = false,
  shadow = false,
  avatarUrl,
}: {
  size?: number;
  bg?: string;
  ink?: string;
  initials?: string | null;
  anonymous?: boolean;
  shadow?: boolean;
  avatarUrl?: string | null;
}) {
  if (!anonymous && avatarUrl && avatarUrl.startsWith('https://')) {
    return (
      <img
        src={avatarUrl}
        alt=""
        style={{
          width: size,
          height: size,
          boxShadow: shadow ? '0 8px 24px rgba(0,0,0,0.08)' : undefined,
        }}
        className="rounded-full object-cover shrink-0 select-none bg-[#ECECEF]"
      />
    );
  }
  return (
    <div
      style={{
        width: size,
        height: size,
        backgroundColor: bg,
        color: ink,
        boxShadow: shadow ? '0 8px 24px rgba(0,0,0,0.08)' : undefined,
      }}
      className="rounded-full flex items-center justify-center shrink-0 select-none font-semibold tracking-[-0.02em]"
      aria-hidden="true"
    >
      {anonymous ? (
        <svg
          width={Math.round(size * 0.46)}
          height={Math.round(size * 0.46)}
          viewBox="0 0 24 24"
          fill="none"
          stroke={ink}
          strokeWidth="2"
          strokeLinecap="round"
          strokeLinejoin="round"
        >
          <path d="M12 3a6 6 0 0 1 6 6v4a4 4 0 0 1-4 4h-4a4 4 0 0 1-4-4V9a6 6 0 0 1 6-6Z" />
          <circle cx="9.5" cy="10.5" r="0.8" fill={ink} />
          <circle cx="14.5" cy="10.5" r="0.8" fill={ink} />
        </svg>
      ) : (
        <span style={{ fontSize: Math.max(12, Math.round(size * 0.34)) }} className="tabular-nums">
          {initials || '•'}
        </span>
      )}
    </div>
  );
}

export function MonochromeSwitch({
  checked,
  onChange,
  label,
  activeColor = '#111111',
  disabled = false,
}: {
  checked: boolean;
  onChange: (value: boolean) => void;
  label: string;
  activeColor?: string;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      style={{ backgroundColor: checked ? activeColor : '#E5E5EA' }}
      className={`relative inline-flex h-[28px] w-[48px] shrink-0 items-center rounded-full transition-colors duration-200 calm-ease ${
        disabled ? 'opacity-50 cursor-not-allowed' : ''
      }`}
    >
      <span
        className={`inline-block h-[22px] w-[22px] rounded-full bg-white shadow-[0_1px_4px_rgba(0,0,0,0.18)] transition-transform duration-200 calm-ease ${
          checked ? 'translate-x-[23px]' : 'translate-x-[3px]'
        }`}
      />
    </button>
  );
}

export function ComposerSheet({
  open,
  onClose,
  title,
  children,
}: {
  open: boolean;
  onClose: () => void;
  title: string;
  children: React.ReactNode;
}) {
  if (!open) return null;
  return (
    <div
      className="fixed inset-0 z-[60] flex items-end justify-center bg-black/35 backdrop-blur-[4px]"
      onClick={onClose}
      role="dialog"
      aria-modal="true"
      aria-label={title}
    >
      <div
        className="sheet-up w-full max-w-[430px] max-h-[88dvh] overflow-y-auto no-scrollbar rounded-t-[28px] bg-white px-5 pt-3 pb-[calc(1.75rem+var(--safe-bottom))] shadow-[0_-12px_40px_rgba(0,0,0,0.12)]"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="mx-auto mb-4 h-1 w-9 rounded-full bg-[#E5E5EA]" />
        <div className="mb-4 flex items-center justify-between">
          <h3 className="text-[17px] font-semibold tracking-[-0.02em] text-[#111111]">{title}</h3>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close"
            className="w-8 h-8 rounded-full bg-[#F5F5F7] flex items-center justify-center text-[#111111] active:scale-90 transition-transform"
          >
            <X size={16} strokeWidth={2} />
          </button>
        </div>
        {children}
      </div>
    </div>
  );
}

export function ConfirmSheet({
  open,
  title,
  description,
  confirmLabel = 'Confirm',
  cancelLabel = 'Cancel',
  destructive = false,
  onConfirm,
  onCancel,
  children,
}: {
  open: boolean;
  title: string;
  description?: string;
  confirmLabel?: string;
  cancelLabel?: string;
  destructive?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
  children?: React.ReactNode;
}) {
  return (
    <ComposerSheet open={open} onClose={onCancel} title={title}>
      <div className="space-y-4">
        {description && (
          <p className="text-[14.5px] text-[#86868B] mm-body">{description}</p>
        )}
        {children}
        <div className="grid grid-cols-2 gap-2.5 pt-1">
          <button
            type="button"
            onClick={onCancel}
            className="min-h-[46px] rounded-full bg-[#F5F5F7] text-[#111111] text-[14.5px] font-medium active:scale-[0.98] transition-transform"
          >
            {cancelLabel}
          </button>
          <button
            type="button"
            onClick={onConfirm}
            className={`min-h-[46px] rounded-full text-white text-[14.5px] font-semibold active:scale-[0.98] transition-transform ${
              destructive ? 'bg-[#EF4444]' : 'bg-[#111111]'
            }`}
          >
            {confirmLabel}
          </button>
        </div>
      </div>
    </ComposerSheet>
  );
}

export function ToastBanner({
  toast,
}: {
  toast: { msg: string; verified?: boolean } | null;
}) {
  if (!toast) return null;
  return (
    <div
      role="status"
      aria-live="polite"
      className="toast-pop fixed top-16 left-1/2 z-[70] px-4 py-2 rounded-full bg-[#111111] text-white text-[13px] font-medium shadow-[0_8px_24px_rgba(0,0,0,0.18)] whitespace-nowrap inline-flex items-center gap-2"
    >
      {toast.verified && <OmnitrixLogo size={15} />}
      <span>{toast.msg}</span>
    </div>
  );
}

import {
  AlertTriangle,
  Check,
  CircleSlash,
  Clock,
  Loader2,
  ShieldAlert,
  Wrench,
  X,
} from 'lucide-react';
import type { ApprovalCard, ToolActivity } from '../lib/backend';

function toolArgPreview(args: Record<string, unknown>): string {
  const candidates = ['command', 'path', 'file', 'query', 'url', 'target'];
  for (const key of candidates) {
    const value = args[key];
    if (typeof value === 'string' && value.trim()) return value.trim();
  }
  try {
    const serialized = JSON.stringify(args);
    return serialized === '{}' ? '' : serialized;
  } catch {
    return '';
  }
}

function toolStatusMeta(status: string) {
  if (status === 'error') {
    return { icon: AlertTriangle, classes: 'text-danger', label: 'Failed' };
  }
  if (status === 'denied') {
    return { icon: AlertTriangle, classes: 'text-danger', label: 'Denied' };
  }
  if (status === 'cancelled') {
    return { icon: CircleSlash, classes: 'text-ink-3', label: 'Cancelled' };
  }
  if (status === 'done' || status === 'success' || status === 'ok') {
    return { icon: Check, classes: 'text-ok', label: 'Done' };
  }
  return { icon: Loader2, classes: 'text-gold animate-spin', label: 'Running' };
}

export function ToolActivityList({ calls }: { calls: ToolActivity[] }) {
  if (calls.length === 0) return null;
  return (
    <div
      className="overflow-hidden rounded-xl border border-line bg-surface-2/45"
      aria-label="Tool activity"
    >
      <div className="flex items-center gap-1.5 border-b border-line/70 px-3 py-1.5">
        <Wrench className="h-3 w-3 text-ink-3" />
        <span className="text-[10px] font-semibold uppercase tracking-[0.14em] text-ink-3">
          Tool activity
        </span>
        <span className="ml-auto text-[10px] tabular-nums text-ink-3">{calls.length}</span>
      </div>
      <div className="divide-y divide-line/60">
        {calls.map((call) => {
          const meta = toolStatusMeta(call.status);
          const Icon = meta.icon;
          const preview = toolArgPreview(call.args ?? {});
          return (
            <div key={call.call_id} className="flex items-start gap-2.5 px-3 py-2">
              <div className="mt-0.5 grid h-5 w-5 shrink-0 place-items-center rounded-md border border-line bg-surface text-ink-3">
                <Wrench className="h-2.5 w-2.5" />
              </div>
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2">
                  <span className="font-mono text-[11.5px] font-medium text-ink">
                    {call.name}
                  </span>
                  <span
                    className={`ml-auto inline-flex shrink-0 items-center gap-1 text-[10.5px] font-medium ${
                      call.status === 'error' || call.status === 'denied'
                        ? 'text-danger'
                        : call.status === 'cancelled'
                          ? 'text-ink-3'
                          : 'text-ink-3'
                    }`}
                  >
                    <Icon className={`h-3 w-3 ${meta.classes}`} />
                    {meta.label}
                  </span>
                </div>
                {preview && (
                  <p
                    className="mt-0.5 truncate font-mono text-[10.5px] leading-relaxed text-ink-3"
                    title={preview}
                  >
                    {preview}
                  </p>
                )}
                {call.summary && (
                  <p className="mt-0.5 line-clamp-2 break-words text-[11px] leading-snug text-ink-2">
                    {call.summary}
                  </p>
                )}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

function riskClasses(risk: string): string {
  if (risk === 'high') return 'border-danger/30 bg-danger/10 text-danger';
  if (risk === 'low') return 'border-line-strong bg-surface-2 text-ink-2';
  return 'border-gold/30 bg-gold/10 text-gold';
}

function expiryLabel(expiresAt: string | null): string | null {
  if (!expiresAt) return null;
  const date = new Date(expiresAt);
  if (Number.isNaN(date.getTime())) return null;
  return `Expires ${date.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' })}`;
}

export function ApprovalCardView({
  approval,
  onResolve,
}: {
  approval: ApprovalCard;
  onResolve?: (approvalId: string, decision: 'allow' | 'deny') => void;
}) {
  if (approval.status !== 'pending') {
    const meta =
      approval.status === 'allow'
        ? { icon: Check, label: 'Allowed', classes: 'border-ok/25 bg-ok/10 text-ok' }
        : approval.status === 'deny'
          ? { icon: X, label: 'Denied', classes: 'border-danger/25 bg-danger/10 text-danger' }
          : approval.status === 'expired'
            ? {
                icon: Clock,
                label: 'Approval expired',
                classes: 'border-line-strong bg-surface-2 text-ink-2',
              }
            : {
                icon: CircleSlash,
                label: 'Approval cancelled',
                classes: 'border-line-strong bg-surface-2 text-ink-2',
              };
    const Icon = meta.icon;
    return (
      <span
        title={approval.command}
        className={`inline-flex max-w-full items-center gap-1.5 rounded-full border px-2 py-0.5 text-[10.5px] font-medium ${meta.classes}`}
      >
        <Icon className="h-3 w-3 shrink-0" />
        <span className="truncate">{meta.label}</span>
      </span>
    );
  }

  const tone =
    approval.risk === 'high'
      ? 'border-danger/30 bg-danger/[0.06]'
      : approval.risk === 'low'
        ? 'border-line-strong bg-surface-2/70'
        : 'border-gold/30 bg-gold/[0.05]';
  const shieldTone =
    approval.risk === 'high'
      ? 'border-danger/25 bg-danger/10 text-danger'
      : approval.risk === 'low'
        ? 'border-line-strong bg-surface-2 text-ink-2'
        : 'border-gold/25 bg-gold/10 text-gold';
  const expiry = expiryLabel(approval.expires_at);
  const disabled = approval.submitting === true || !onResolve;

  return (
    <div
      role="group"
      aria-label="Approval request"
      className={`allow-select overflow-hidden rounded-xl border shadow-[0_12px_30px_-24px_rgba(0,0,0,0.8)] ${tone}`}
    >
      <div className="flex flex-wrap items-center gap-2.5 px-3.5 py-2.5">
        <span
          className={`grid h-7 w-7 shrink-0 place-items-center rounded-lg border ${shieldTone}`}
        >
          <ShieldAlert className="h-3.5 w-3.5" />
        </span>
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[12.5px] font-semibold text-ink">Approval required</span>
            <span
              className={`rounded-full border px-1.5 py-[1px] text-[9.5px] font-semibold uppercase tracking-[0.12em] ${riskClasses(approval.risk)}`}
            >
              {approval.risk} risk
            </span>
          </div>
          <p className="mt-0.5 text-[11px] text-ink-3">
            {approval.risk === 'high'
              ? 'This action can change files or run a command on this device.'
              : 'Review the request before continuing.'}
          </p>
        </div>
        {expiry && <span className="ml-auto text-[10.5px] text-ink-3">{expiry}</span>}
      </div>

      <pre className="mx-3.5 max-h-36 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-line bg-bg/70 px-3 py-2 font-mono text-[11px] leading-relaxed text-ink-2">
        {approval.command}
      </pre>

      {approval.error && (
        <p
          className="mx-3.5 mt-2 flex items-start gap-1.5 text-[11px] leading-snug text-danger"
          role="alert"
        >
          <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" />
          <span className="min-w-0 break-words">{approval.error}</span>
        </p>
      )}

      <div className="mt-2.5 flex items-center justify-end gap-2 border-t border-line/60 bg-surface/30 px-3.5 py-2.5">
        {approval.submitting && (
          <span className="mr-auto inline-flex items-center gap-1.5 text-[11px] text-ink-3">
            <Loader2 className="h-3 w-3 animate-spin" />
            Sending decision…
          </span>
        )}
        <button
          type="button"
          onClick={() => onResolve?.(approval.approval_id, 'deny')}
          disabled={disabled}
          className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-line-strong bg-surface-2 px-3 text-[11.5px] font-medium text-ink-2 transition-colors hover:bg-surface-3 hover:text-ink disabled:cursor-not-allowed disabled:opacity-45 active:scale-95"
        >
          <X className="h-3 w-3" />
          Deny
        </button>
        <button
          type="button"
          onClick={() => onResolve?.(approval.approval_id, 'allow')}
          disabled={disabled}
          className="inline-flex h-8 items-center gap-1.5 rounded-lg bg-ink px-3 text-[11.5px] font-semibold text-bg transition-opacity hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-45 active:scale-95"
        >
          <Check className="h-3 w-3" />
          Allow
        </button>
      </div>
    </div>
  );
}

import { useId } from 'react';
import { AGENTS, type AgentId } from '../lib/agents';

export function YuktevaMark({ className = 'h-9 w-9' }: { className?: string }) {
  const gradientId = `yk-${useId().replace(/:/g, '')}`;

  return (
    <svg viewBox="0 0 40 40" className={className} role="img" aria-label="YUKTEVA">
      <defs>
        <linearGradient id={gradientId} x1="4" y1="4" x2="36" y2="36" gradientUnits="userSpaceOnUse">
          <stop offset="0" stopColor="#e8ad5f" />
          <stop offset="0.52" stopColor="#f2ede3" />
          <stop offset="1" stopColor="#58b8b1" />
        </linearGradient>
      </defs>
      <rect
        x="1.25"
        y="1.25"
        width="37.5"
        height="37.5"
        rx="11"
        fill="#15151a"
        stroke={`url(#${gradientId})`}
        strokeOpacity="0.7"
        strokeWidth="1.4"
      />
      <path
        d="M12.5 12.5 L20 21 L27.5 12.5"
        fill="none"
        stroke={`url(#${gradientId})`}
        strokeWidth="2.7"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <path
        d="M20 21 V28.5"
        fill="none"
        stroke={`url(#${gradientId})`}
        strokeWidth="2.7"
        strokeLinecap="round"
      />
      <circle cx="20" cy="21" r="1.9" fill="#f4efe5" />
    </svg>
  );
}

const AVATAR_SIZES = {
  sm: 'h-7 w-7 rounded-[9px] text-[11px]',
  md: 'h-8 w-8 rounded-[10px] text-[12.5px]',
  lg: 'h-11 w-11 rounded-[14px] text-[16px]',
  xl: 'h-16 w-16 rounded-[22px] text-[25px]',
} as const;

export function AgentAvatar({
  agent,
  size = 'md',
  className = '',
}: {
  agent: AgentId;
  size?: keyof typeof AVATAR_SIZES;
  className?: string;
}) {
  const meta = AGENTS[agent];
  const palette =
    agent === 'parth'
      ? 'border-gold/25 bg-gold/10 text-gold'
      : 'border-teal/25 bg-teal/10 text-teal';

  return (
    <span
      aria-hidden="true"
      className={`inline-grid shrink-0 place-items-center border font-display font-semibold tracking-wide ${AVATAR_SIZES[size]} ${palette} ${className}`}
    >
      {meta.monogram}
    </span>
  );
}

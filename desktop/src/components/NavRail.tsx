import { Settings2, Sun, Moon } from 'lucide-react';
import { AGENTS, AGENT_ORDER, type AgentId } from '../lib/agents';
import type { Theme } from '../lib/theme';
import { YuktevaMark } from './Logo';

interface NavRailProps {
  activeAgent: AgentId;
  onSelectAgent: (agent: AgentId) => void;
  section: 'chat' | 'settings';
  onToggleSettings: () => void;
  theme: Theme;
  onToggleTheme: () => void;
}

export function NavRail({
  activeAgent,
  onSelectAgent,
  section,
  onToggleSettings,
  theme,
  onToggleTheme,
}: NavRailProps) {
  return (
    <nav
      aria-label="YUKTEVA navigation"
      className="flex w-[64px] shrink-0 flex-col items-center gap-2 border-r border-line bg-surface px-2 py-3.5"
    >
      <div className="mb-3 grid h-10 w-10 place-items-center" title="YUKTEVA">
        <YuktevaMark className="h-9 w-9" />
      </div>

      <div
        className="flex flex-col items-center gap-1.5 rounded-2xl border border-line bg-surface-2/60 p-1.5"
        role="group"
        aria-label="Active agent"
      >
        {AGENT_ORDER.map((agent) => {
          const meta = AGENTS[agent];
          const active = agent === activeAgent;
          const activeClasses =
            agent === 'parth'
              ? 'bg-[#e2a355] text-[#17120a] shadow-[0_0_0_1px_rgba(226,163,85,0.4),0_8px_22px_-8px_rgba(226,163,85,0.6)]'
              : 'bg-[#58b8b1] text-[#04201e] shadow-[0_0_0_1px_rgba(88,184,177,0.4),0_8px_22px_-8px_rgba(88,184,177,0.55)]';

          return (
            <button
              key={agent}
              type="button"
              onClick={() => onSelectAgent(agent)}
              aria-label={`Switch to ${meta.name} — ${meta.role}`}
              aria-pressed={active}
              title={`${meta.name} · ${meta.role} (${meta.shortcut})`}
              className={`grid h-10 w-10 place-items-center rounded-xl font-display text-[13px] font-semibold tracking-wide transition-all duration-200 ${
                active
                  ? activeClasses
                  : 'text-ink-3 hover:bg-surface-3 hover:text-ink active:scale-95'
              }`}
            >
              {meta.monogram}
            </button>
          );
        })}
      </div>

      <div className="flex-1" />

      <button
        type="button"
        onClick={onToggleTheme}
        aria-label={theme === 'dark' ? 'Switch to Ivory light theme' : 'Switch to Obsidian dark theme'}
        title={theme === 'dark' ? 'Switch to Ivory light theme' : 'Switch to Obsidian dark theme'}
        className="grid h-10 w-10 place-items-center rounded-xl text-ink-3 transition-colors duration-200 hover:bg-surface-2 hover:text-ink active:scale-95"
      >
        {theme === 'dark' ? <Sun className="h-[17px] w-[17px]" /> : <Moon className="h-[17px] w-[17px]" />}
      </button>

      <button
        type="button"
        onClick={onToggleSettings}
        aria-label={section === 'settings' ? 'Back to chats' : 'Open settings'}
        aria-pressed={section === 'settings'}
        title={section === 'settings' ? 'Back to chats (Esc)' : 'Settings (Ctrl ,)'}
        className={`grid h-10 w-10 place-items-center rounded-xl border transition-all duration-200 active:scale-95 ${
          section === 'settings'
            ? 'border-line-strong bg-surface-3 text-ink'
            : 'border-transparent text-ink-3 hover:bg-surface-2 hover:text-ink'
        }`}
      >
        <Settings2 className="h-[17px] w-[17px]" />
      </button>
    </nav>
  );
}

import { BookOpen, Settings2, Sun, Moon } from 'lucide-react';
import { AGENTS, AGENT_ORDER, type AgentId } from '../lib/agents';
import type { Theme } from '../lib/theme';
import { YuktevaMark } from './Logo';

interface NavRailProps {
  activeAgent: AgentId;
  onSelectAgent: (agent: AgentId) => void;
  section: 'chat' | 'study' | 'settings';
  onToggleStudy: () => void;
  onToggleSettings: () => void;
  theme: Theme;
  onToggleTheme: () => void;
}

export function NavRail({
  activeAgent,
  onSelectAgent,
  section,
  onToggleStudy,
  onToggleSettings,
  theme,
  onToggleTheme,
}: NavRailProps) {
  return (
    <nav
      aria-label="YUKTEVA navigation"
      className="flex w-[64px] shrink-0 flex-col items-center gap-2 border-r border-line bg-surface px-2 py-3.5"
    >
      <div className="mb-1.5 grid h-10 w-10 place-items-center" title="YUKTEVA">
        <YuktevaMark className="h-9 w-9" />
      </div>

      <div
        className="flex flex-col items-center gap-1.5 rounded-2xl border border-line/90 bg-surface-2/55 p-1.5 shadow-[inset_0_1px_0_rgba(255,255,255,0.025)]"
        role="group"
        aria-label="Active agent"
      >
        {AGENT_ORDER.map((agent) => {
          const meta = AGENTS[agent];
          const active = agent === activeAgent;
          const activeClasses =
            agent === 'parth'
              ? 'bg-[#e2a355] text-[#17120a] shadow-[0_0_0_1px_rgba(226,163,85,0.36),0_6px_16px_-8px_rgba(226,163,85,0.55)]'
              : 'bg-[#58b8b1] text-[#04201e] shadow-[0_0_0_1px_rgba(88,184,177,0.36),0_6px_16px_-8px_rgba(88,184,177,0.5)]';

          return (
            <button
              key={agent}
              type="button"
              onClick={() => onSelectAgent(agent)}
              aria-label={`Switch to ${meta.name} — ${meta.role}`}
              aria-pressed={active}
              title={`${meta.name} · ${meta.role} (${meta.shortcut})`}
              className={`grid h-10 w-10 place-items-center rounded-xl font-display text-[13px] font-semibold tracking-wide transition-all duration-150 active:scale-95 ${
                active
                  ? activeClasses
                  : 'text-ink-3 hover:bg-surface-3 hover:text-ink'
              }`}
            >
              {meta.monogram}
            </button>
          );
        })}
      </div>

      <div aria-hidden="true" className="h-px w-7 shrink-0 bg-line" />

      <div
        className="flex flex-col items-center gap-1.5"
        role="group"
        aria-label="Workspace"
      >
        <button
          type="button"
          onClick={onToggleStudy}
          aria-label={section === 'study' ? 'Back to chats' : 'Open study'}
          aria-pressed={section === 'study'}
          title={section === 'study' ? 'Back to chats (Esc)' : 'Study workspace'}
          className={`relative grid h-10 w-10 place-items-center rounded-xl border transition-all duration-150 active:scale-95 ${
            section === 'study'
              ? 'border-gold/35 bg-gold/[0.11] text-gold shadow-[inset_0_1px_0_rgba(255,255,255,0.04)]'
              : 'border-transparent text-ink-3 hover:border-line hover:bg-surface-2 hover:text-ink'
          }`}
        >
          {section === 'study' && (
            <span
              aria-hidden="true"
              className="absolute -left-[7px] top-1/2 h-4 w-[2px] -translate-y-1/2 rounded-r-full bg-gold"
            />
          )}
          <BookOpen className="h-[17px] w-[17px]" />
        </button>
      </div>

      <div className="flex-1" />

      <div
        className="flex flex-col items-center gap-1.5 border-t border-line/80 pt-2.5"
        role="group"
        aria-label="Preferences"
      >
        <button
          type="button"
          onClick={onToggleTheme}
          aria-label={theme === 'dark' ? 'Switch to Ivory light theme' : 'Switch to Obsidian dark theme'}
          title={theme === 'dark' ? 'Switch to Ivory light theme' : 'Switch to Obsidian dark theme'}
          className="grid h-10 w-10 place-items-center rounded-xl border border-transparent text-ink-3 transition-colors duration-150 hover:border-line hover:bg-surface-2 hover:text-ink active:scale-95"
        >
          {theme === 'dark' ? <Sun className="h-[17px] w-[17px]" /> : <Moon className="h-[17px] w-[17px]" />}
        </button>

        <button
          type="button"
          onClick={onToggleSettings}
          aria-label={section === 'settings' ? 'Back to chats' : 'Open settings'}
          aria-pressed={section === 'settings'}
          title={section === 'settings' ? 'Back to chats (Esc)' : 'Settings (Ctrl ,)'}
          className={`relative grid h-10 w-10 place-items-center rounded-xl border transition-all duration-150 active:scale-95 ${
            section === 'settings'
              ? 'border-line-strong bg-surface-3 text-ink shadow-[inset_0_1px_0_rgba(255,255,255,0.04)]'
              : 'border-transparent text-ink-3 hover:border-line hover:bg-surface-2 hover:text-ink'
          }`}
        >
          {section === 'settings' && (
            <span
              aria-hidden="true"
              className="absolute -left-[7px] top-1/2 h-4 w-[2px] -translate-y-1/2 rounded-r-full bg-ink-2"
            />
          )}
          <Settings2 className="h-[17px] w-[17px]" />
        </button>
      </div>
    </nav>
  );
}

import { useState } from 'react';
import {
  AlertTriangle,
  BookOpen,
  CheckCircle2,
  Circle,
  CircleDot,
  Loader2,
  RefreshCw,
  X,
} from 'lucide-react';
import type { AgentId } from '../lib/agents';
import type { StudyController } from '../lib/useStudy';

interface StudyPanelProps {
  study: StudyController;
  agent: AgentId;
  isMock?: boolean;
}

const GRADE_OPTIONS: Array<{ value: string; label: string }> = [
  { value: 'correct', label: 'Correct' },
  { value: 'partial', label: 'Partial' },
  { value: 'missed', label: 'Missed' },
];

export function StudyPanel({ study, agent, isMock = false }: StudyPanelProps) {
  const isParth = agent === 'parth';
  const accentText = isParth ? 'text-gold' : 'text-teal';
  const accentBorder = isParth ? 'border-gold/30' : 'border-teal/30';
  const accentButton = isParth
    ? 'border-gold/35 bg-gold/10 text-gold hover:bg-gold/15'
    : 'border-teal/35 bg-teal/10 text-teal hover:bg-teal/15';
  const [path, setPath] = useState('');
  const [exam, setExam] = useState('');
  const [startExam, setStartExam] = useState('');
  const [gradeNote, setGradeNote] = useState('');

  const state = study.state;
  const active = state?.active ?? null;
  const subjects = state?.subjects ?? [];
  const actionsDisabled = study.busy || isMock;

  const run = (action: Parameters<StudyController['run']>[0], payload?: Record<string, unknown>) => {
    void study.run(action, payload);
  };

  return (
    <aside
      aria-label="Study panel"
      className="absolute inset-y-0 right-0 z-30 flex w-[380px] max-w-[92vw] flex-col border-l border-line bg-surface shadow-2xl"
    >
      <div className="flex items-start gap-3 border-b border-line px-4 py-3.5">
        <span
          className={`grid h-9 w-9 shrink-0 place-items-center rounded-xl border ${accentBorder} ${accentText}`}
        >
          <BookOpen className="h-4 w-4" />
        </span>
        <div className="min-w-0 flex-1">
          <h2 className="font-display text-[14px] font-semibold text-ink">Study</h2>
          <p className="mt-0.5 text-[11.5px] text-ink-3">
            Subjects, active recall, and spaced review.
          </p>
        </div>
        <button
          type="button"
          onClick={() => study.setOpen(false)}
          aria-label="Close study panel"
          title="Close study panel"
          className="grid h-7 w-7 shrink-0 place-items-center rounded-lg text-ink-3 transition-colors hover:bg-surface-2 hover:text-ink active:scale-95"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      <div className="scroll-stable min-h-0 flex-1 space-y-4 overflow-y-auto px-4 py-4">
        {isMock && (
          <div className="rounded-xl border border-gold/25 bg-gold/[0.08] px-3 py-2.5 text-[11.5px] leading-relaxed text-ink-2">
            Browser preview mock — study mode needs the desktop app and the local runtime.
          </div>
        )}

        {study.error && (
          <div
            role="alert"
            className="flex items-start gap-2 rounded-xl border border-danger/25 bg-danger/10 px-3 py-2.5 text-[11.5px] leading-relaxed text-danger"
          >
            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            <span className="min-w-0 flex-1 break-words">{study.error}</span>
          </div>
        )}

        {study.notice && (
          <div
            role="status"
            className={`flex items-start gap-2 rounded-xl border px-3 py-2.5 text-[11.5px] leading-relaxed ${
              study.notice.ok
                ? 'border-line bg-surface-2/70 text-ink-2'
                : 'border-danger/25 bg-danger/10 text-danger'
            }`}
          >
            {study.notice.ok ? (
              <CircleDot className={`mt-0.5 h-3.5 w-3.5 shrink-0 ${accentText}`} />
            ) : (
              <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            )}
            <span className="min-w-0 flex-1 whitespace-pre-wrap break-words">
              {study.notice.text}
            </span>
          </div>
        )}

        <section className="overflow-hidden rounded-2xl border border-line bg-surface-2/50">
          <div className="flex items-center justify-between gap-2 border-b border-line px-3.5 py-2.5">
            <h3 className="text-[12px] font-semibold text-ink">Current status</h3>
            <button
              type="button"
              onClick={() => void study.refresh()}
              disabled={study.loading || isMock}
              aria-label="Refresh study status"
              title="Refresh study status"
              className="grid h-6 w-6 place-items-center rounded-md text-ink-3 transition-colors hover:bg-surface-2 hover:text-ink disabled:cursor-not-allowed disabled:opacity-45"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${study.loading ? 'animate-spin' : ''}`} />
            </button>
          </div>
          <div className="px-3.5 py-3">
            {study.loading && !state ? (
              <p className="flex items-center gap-2 text-[12px] text-ink-3">
                <Loader2 className="h-3.5 w-3.5 animate-spin" /> Loading study state…
              </p>
            ) : (
              <p className="whitespace-pre-wrap break-words text-[12px] leading-relaxed text-ink-2">
                {state?.status?.trim() || 'No active subject.'}
              </p>
            )}
            {active && (
              <div className="mt-2.5 flex flex-wrap items-center gap-1.5 text-[10.5px] text-ink-3">
                <span className="rounded-full border border-line bg-surface px-2 py-0.5 font-mono">
                  {active.slug}
                </span>
                <span className="rounded-full border border-line bg-surface px-2 py-0.5">
                  {active.mode}
                </span>
                <span className="rounded-full border border-line bg-surface px-2 py-0.5 tabular-nums">
                  concept {active.current + 1}
                </span>
              </div>
            )}
          </div>

          {active && (
            <div className="space-y-3 border-t border-line px-3.5 py-3">
              <div className="flex flex-wrap gap-1.5">
                <button
                  type="button"
                  onClick={() => run('next')}
                  disabled={actionsDisabled}
                  className={`rounded-lg border px-2.5 py-1.5 text-[11.5px] font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-45 ${accentButton}`}
                >
                  Next concept
                </button>
                <button
                  type="button"
                  onClick={() => run('review')}
                  disabled={actionsDisabled}
                  className="rounded-lg border border-line-strong bg-surface px-2.5 py-1.5 text-[11.5px] font-medium text-ink-2 transition-colors hover:bg-surface-2 disabled:cursor-not-allowed disabled:opacity-45"
                >
                  Review due
                </button>
                <button
                  type="button"
                  onClick={() => run('checklist')}
                  disabled={actionsDisabled}
                  className="rounded-lg border border-line-strong bg-surface px-2.5 py-1.5 text-[11.5px] font-medium text-ink-2 transition-colors hover:bg-surface-2 disabled:cursor-not-allowed disabled:opacity-45"
                >
                  Checklist
                </button>
                <button
                  type="button"
                  onClick={() => run('off')}
                  disabled={actionsDisabled}
                  className="rounded-lg border border-line-strong bg-surface px-2.5 py-1.5 text-[11.5px] font-medium text-ink-3 transition-colors hover:border-danger/30 hover:text-danger disabled:cursor-not-allowed disabled:opacity-45"
                >
                  End study
                </button>
              </div>

              <div className="rounded-xl border border-line bg-surface px-3 py-2.5">
                <p className="text-[11px] font-medium text-ink-2">Grade the current concept</p>
                <input
                  type="text"
                  value={gradeNote}
                  onChange={(event) => setGradeNote(event.target.value)}
                  placeholder="Optional note"
                  aria-label="Grade note"
                  disabled={actionsDisabled}
                  className="mt-2 h-8 w-full rounded-lg border border-line bg-bg/50 px-2.5 text-[11.5px] text-ink outline-none placeholder:text-ink-3/70 focus:border-line-strong disabled:opacity-50"
                />
                <div className="mt-2 flex flex-wrap gap-1.5">
                  {GRADE_OPTIONS.map((option) => (
                    <button
                      key={option.value}
                      type="button"
                      onClick={() =>
                        run('grade', { result: option.value, note: gradeNote.trim() })
                      }
                      disabled={actionsDisabled}
                      className={`inline-flex items-center gap-1 rounded-lg border px-2.5 py-1.5 text-[11.5px] font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-45 ${
                        option.value === 'correct'
                          ? 'border-ok/30 bg-ok/10 text-ok hover:bg-ok/15'
                          : option.value === 'partial'
                            ? 'border-gold/30 bg-gold/10 text-gold hover:bg-gold/15'
                            : 'border-danger/30 bg-danger/10 text-danger hover:bg-danger/15'
                      }`}
                    >
                      {option.value === 'correct' ? (
                        <CheckCircle2 className="h-3 w-3" />
                      ) : option.value === 'missed' ? (
                        <Circle className="h-3 w-3" />
                      ) : (
                        <CircleDot className="h-3 w-3" />
                      )}
                      {option.label}
                    </button>
                  ))}
                </div>
              </div>

              <div className="flex items-center gap-2">
                <input
                  type="date"
                  value={exam}
                  onChange={(event) => setExam(event.target.value)}
                  aria-label="Exam date"
                  disabled={actionsDisabled}
                  className="h-8 min-w-0 flex-1 rounded-lg border border-line bg-surface px-2.5 text-[11.5px] text-ink outline-none focus:border-line-strong disabled:opacity-50"
                />
                <button
                  type="button"
                  onClick={() => run('exam', { exam: exam.trim() })}
                  disabled={actionsDisabled}
                  className="h-8 shrink-0 rounded-lg border border-line-strong bg-surface px-2.5 text-[11.5px] font-medium text-ink-2 transition-colors hover:bg-surface-2 disabled:cursor-not-allowed disabled:opacity-45"
                >
                  Set exam
                </button>
              </div>
            </div>
          )}
        </section>

        <section>
          <h3 className="mb-2 text-[12px] font-semibold text-ink">Subjects</h3>
          {subjects.length === 0 ? (
            <div className="rounded-xl border border-dashed border-line-strong/70 px-3.5 py-4 text-[11.5px] leading-relaxed text-ink-3">
              {isMock
                ? 'No subjects are available in the browser preview.'
                : 'No study subjects were found yet. Start one from a folder or file below.'}
            </div>
          ) : (
            <ul className="space-y-1.5">
              {subjects.map((subject) => (
                <li
                  key={subject.slug}
                  className="flex items-center justify-between gap-2 rounded-xl border border-line bg-surface-2/40 px-3 py-2.5"
                >
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-[12.5px] font-medium text-ink" title={subject.title}>
                      {subject.title}
                    </p>
                    <p className="mt-0.5 truncate text-[10.5px] text-ink-3" title={subject.source}>
                      {subject.chunks} concepts
                      {typeof subject.due === 'number' ? ` · ${subject.due} due` : ''}
                      {subject.source ? ` · ${subject.source}` : ''}
                    </p>
                  </div>
                  <button
                    type="button"
                    onClick={() => run('open', { slug: subject.slug })}
                    disabled={actionsDisabled}
                    aria-label={`Open ${subject.title}`}
                    className="shrink-0 rounded-lg border border-line-strong bg-surface px-2.5 py-1.5 text-[11px] font-medium text-ink-2 transition-colors hover:bg-surface-2 disabled:cursor-not-allowed disabled:opacity-45"
                  >
                    Open
                  </button>
                </li>
              ))}
            </ul>
          )}
        </section>

        <section className="rounded-2xl border border-line bg-surface-2/50 p-3.5">
          <h3 className="text-[12px] font-semibold text-ink">Start a subject</h3>
          <p className="mt-0.5 text-[11px] leading-relaxed text-ink-3">
            Point study mode at a folder or file, or enter an existing subject slug.
          </p>
          <input
            type="text"
            value={path}
            onChange={(event) => setPath(event.target.value)}
            placeholder="Folder or file path"
            aria-label="Study subject path"
            disabled={actionsDisabled}
            className="mt-2.5 h-9 w-full rounded-lg border border-line bg-bg/50 px-2.5 text-[12px] text-ink outline-none placeholder:text-ink-3/70 focus:border-line-strong disabled:opacity-50"
          />
          <div className="mt-2 flex items-center gap-2">
            <input
              type="date"
              value={startExam}
              onChange={(event) => setStartExam(event.target.value)}
              aria-label="Start exam date"
              disabled={actionsDisabled}
              className="h-9 min-w-0 flex-1 rounded-lg border border-line bg-bg/50 px-2.5 text-[12px] text-ink outline-none focus:border-line-strong disabled:opacity-50"
            />
            <button
              type="button"
              onClick={() => run('start', { path: path.trim(), exam: startExam.trim() })}
              disabled={actionsDisabled || !path.trim()}
              className={`h-9 shrink-0 rounded-lg border px-3 text-[12px] font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-45 ${accentButton}`}
            >
              Start subject
            </button>
          </div>
        </section>
      </div>
    </aside>
  );
}

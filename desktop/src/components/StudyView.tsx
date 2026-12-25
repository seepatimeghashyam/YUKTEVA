import { useEffect, useState, type FormEvent, type ReactNode } from 'react';
import {
  AlertTriangle,
  BookOpen,
  ChevronRight,
  CircleDot,
  FileText,
  FolderOpen,
  Loader2,
  PanelLeftClose,
  PanelLeftOpen,
  Plus,
  RefreshCw,
  Trash2,
} from 'lucide-react';
import type { Conversation, StudySubject, StudyUnit } from '../lib/backend';
import {
  readStudySidebarCollapsed,
  storeStudySidebarCollapsed,
} from '../lib/studySidebar';
import type { StudyController } from '../lib/useStudy';

interface StudyViewProps {
  study: StudyController;
  isMock?: boolean;
  selectedConversationId: string | null;
  onSelectUnit: (unit: StudyUnit) => void;
  onConversationCreated: (conversation: Conversation) => void;
  onConversationsRemoved: (ids: string[]) => void;
  children?: ReactNode;
}

function baseName(path: string): string {
  const cleaned = path.trim().replace(/[\\/]+$/, '');
  const parts = cleaned.split(/[\\/]/);
  return parts[parts.length - 1] || cleaned;
}

function StudyContextBar({
  subject,
  unit,
  leading,
}: {
  subject: StudySubject;
  unit: StudyUnit;
  leading?: ReactNode;
}) {
  const folderMissing = subject.folder_exists === false;
  const fileMissing = Boolean(unit.file) && unit.file_exists === false;

  return (
    <div
      aria-label="Study workspace context"
      className="flex h-9 shrink-0 items-center gap-2 border-b border-line/80 bg-surface/70 px-5 text-[11px] text-ink-3"
    >
      {leading}
      <BookOpen className="h-3.5 w-3.5 shrink-0 text-gold" />
      <span
        className="min-w-0 truncate font-medium text-ink-2"
        title={`${subject.name} · ${unit.title}`}
      >
        {`${subject.name} · ${unit.title}`}
      </span>
      {unit.file && (
        <>
          <ChevronRight aria-hidden="true" className="h-3 w-3 shrink-0 text-line-strong" />
          <span
            className={`inline-flex min-w-0 items-center gap-1 ${
              fileMissing ? 'text-danger' : 'text-ink-3'
            }`}
            title={unit.file}
          >
            <FileText className="h-3 w-3 shrink-0" />
            <span className="truncate">
              {baseName(unit.file)}
              {fileMissing ? ' · missing' : ''}
            </span>
          </span>
        </>
      )}
      <span
        className={`ml-auto inline-flex min-w-0 max-w-[48%] items-center gap-1.5 ${
          folderMissing ? 'text-danger' : 'text-ink-3'
        }`}
        title={subject.folder}
      >
        {folderMissing ? (
          <AlertTriangle className="h-3 w-3 shrink-0" />
        ) : (
          <FolderOpen className="h-3 w-3 shrink-0" />
        )}
        <span className="truncate">Folder {subject.folder}</span>
      </span>
    </div>
  );
}

function SubjectRow({
  subject,
  selectedConversationId,
  busy,
  isMock,
  onSelectUnit,
  onDeleteSubject,
  onAddUnit,
  onDeleteUnit,
}: {
  subject: StudySubject;
  selectedConversationId: string | null;
  busy: boolean;
  isMock: boolean;
  onSelectUnit: (unit: StudyUnit) => void;
  onDeleteSubject: (subject: StudySubject) => void;
  onAddUnit: (subject: StudySubject, title: string, file: string) => void;
  onDeleteUnit: (subject: StudySubject, unit: StudyUnit) => void;
}) {
  const [title, setTitle] = useState('');
  const [file, setFile] = useState('');
  const disabled = busy || isMock;
  const units = subject.units ?? [];
  const folderMissing = subject.folder_exists === false;

  const submitUnit = (event: FormEvent) => {
    event.preventDefault();
    if (disabled) return;
    if (!title.trim() && !file.trim()) return;
    onAddUnit(subject, title.trim(), file.trim());
    setTitle('');
    setFile('');
  };

  return (
    <section className="rounded-2xl border border-line bg-surface-2/45 p-3 transition-colors hover:border-line-strong/70">
      <div className="flex items-start gap-2">
        <div className="min-w-0 flex-1">
          <h3 className="truncate font-display text-[13px] font-semibold text-ink" title={subject.name}>
            {subject.name}
          </h3>
          <p
            className={`mt-0.5 flex items-center gap-1 truncate text-[10.5px] ${
              folderMissing ? 'text-danger' : 'text-ink-3'
            }`}
            title={subject.folder}
          >
            <FolderOpen className="h-3 w-3 shrink-0" />
            <span className="truncate">{subject.folder}</span>
          </p>
          {folderMissing && (
            <p className="mt-1 text-[10.5px] leading-snug text-danger">
              Linked folder is missing on disk.
            </p>
          )}
        </div>
        <button
          type="button"
          onClick={() => onDeleteSubject(subject)}
          disabled={disabled}
          aria-label={`Delete subject ${subject.name}`}
          title="Delete subject"
          className="grid h-7 w-7 shrink-0 place-items-center rounded-lg text-ink-3/70 transition-colors hover:bg-danger/10 hover:text-danger disabled:cursor-not-allowed disabled:opacity-45"
        >
          <Trash2 className="h-3.5 w-3.5" />
        </button>
      </div>

      {units.length > 0 ? (
        <ul className="mt-2.5 space-y-1">
          {units.map((unit) => {
            const active = unit.conversation_id === selectedConversationId;
            const fileLabel = unit.file ? baseName(unit.file) : '';
            const fileMissing = Boolean(unit.file) && unit.file_exists === false;
            return (
              <li key={unit.id} className="group/unit flex items-center gap-1">
                <button
                  type="button"
                  onClick={() => onSelectUnit(unit)}
                  aria-pressed={active}
                  className={`relative flex min-w-0 flex-1 items-center gap-2 rounded-xl border px-2.5 py-2 text-left transition-colors duration-150 ${
                    active
                      ? 'border-gold/35 bg-gold/[0.10] text-ink'
                      : 'border-transparent text-ink-2 hover:bg-surface-2 hover:text-ink'
                  }`}
                >
                  {active && (
                    <span
                      aria-hidden="true"
                      className="absolute left-0 top-1/2 h-4 w-[2.5px] -translate-y-1/2 rounded-r-full bg-gold"
                    />
                  )}
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-[12px] font-medium">{unit.title}</span>
                    <span
                      className={`mt-1 inline-flex max-w-full items-center gap-1 rounded-md border px-1.5 py-0.5 text-[9.5px] leading-none ${
                        fileMissing
                          ? 'border-danger/25 bg-danger/10 text-danger'
                          : 'border-line/80 bg-surface/65 text-ink-3'
                      }`}
                      title={unit.file || 'Whole folder'}
                    >
                      {fileMissing ? (
                        <AlertTriangle className="h-2.5 w-2.5 shrink-0" />
                      ) : unit.file ? (
                        <FileText className="h-2.5 w-2.5 shrink-0" />
                      ) : (
                        <FolderOpen className="h-2.5 w-2.5 shrink-0" />
                      )}
                      <span className="truncate">
                        {unit.file
                          ? `${fileLabel}${fileMissing ? ' · missing' : ''}`
                          : 'Whole folder'}
                      </span>
                    </span>
                  </span>
                </button>
                <button
                  type="button"
                  onClick={() => onDeleteUnit(subject, unit)}
                  disabled={disabled}
                  aria-label={`Delete unit ${unit.title}`}
                  title="Delete unit"
                  className="grid h-7 w-7 shrink-0 place-items-center rounded-lg text-ink-3/70 opacity-60 transition-all duration-150 hover:bg-danger/10 hover:text-danger group-hover/unit:opacity-100 group-focus-within/unit:opacity-100 disabled:cursor-not-allowed disabled:opacity-45"
                >
                  <Trash2 className="h-3 w-3" />
                </button>
              </li>
            );
          })}
        </ul>
      ) : (
        <p className="mt-2.5 rounded-xl border border-dashed border-line px-2.5 py-2 text-[11px] text-ink-3">
          No unit subchats yet.
        </p>
      )}

      <details className="group mt-2.5 rounded-xl border border-line/80 bg-surface/45">
        <summary className="flex cursor-pointer list-none items-center gap-1.5 rounded-xl px-2.5 py-2 text-[11px] font-medium text-ink-2 transition-colors hover:text-ink [&::-webkit-details-marker]:hidden">
          <Plus className="h-3 w-3 transition-transform duration-150 group-open:rotate-45" />
          Add unit subchat
        </summary>
        <form onSubmit={submitUnit} className="space-y-1.5 border-t border-line/80 p-2.5">
          <input
            type="text"
            value={title}
            onChange={(event) => setTitle(event.target.value)}
            placeholder="Unit title (e.g. Unit 5)"
            aria-label={`Unit title for ${subject.name}`}
            disabled={disabled}
            className="h-9 w-full rounded-lg border border-line bg-bg/50 px-2 text-[11.5px] text-ink outline-none transition-colors placeholder:text-ink-3/70 focus:border-line-strong focus:ring-2 focus:ring-gold/10 disabled:opacity-50"
          />
          <input
            type="text"
            value={file}
            onChange={(event) => setFile(event.target.value)}
            placeholder="Optional file inside folder"
            aria-label={`Unit file for ${subject.name}`}
            disabled={disabled}
            className="h-9 w-full rounded-lg border border-line bg-bg/50 px-2 text-[11.5px] text-ink outline-none transition-colors placeholder:text-ink-3/70 focus:border-line-strong focus:ring-2 focus:ring-gold/10 disabled:opacity-50"
          />
          <button
            type="submit"
            disabled={disabled || (!title.trim() && !file.trim())}
            className="h-9 w-full rounded-lg border border-gold/35 bg-gold/10 px-2.5 text-[11.5px] font-medium text-gold transition-colors hover:bg-gold/15 disabled:cursor-not-allowed disabled:opacity-45"
          >
            Add unit
          </button>
        </form>
      </details>
    </section>
  );
}

export function StudyView({
  study,
  isMock = false,
  selectedConversationId,
  onSelectUnit,
  onConversationCreated,
  onConversationsRemoved,
  children,
}: StudyViewProps) {
  const [name, setName] = useState('');
  const [folder, setFolder] = useState('');
  const [sidebarCollapsed, setSidebarCollapsed] = useState<boolean>(() =>
    readStudySidebarCollapsed(),
  );
  const state = study.state;
  const subjects = state?.subjects ?? [];
  const disabled = study.busy || isMock;
  const toggleSidebar = () => setSidebarCollapsed((previous) => !previous);

  useEffect(() => {
    storeStudySidebarCollapsed(sidebarCollapsed);
  }, [sidebarCollapsed]);

  const activeUnit = selectedConversationId
    ? subjects
        .flatMap((subject) =>
          (subject.units ?? [])
            .filter((unit) => unit.conversation_id === selectedConversationId)
            .map((unit) => ({ subject, unit })),
        )[0]
    : undefined;

  const submitSubject = async (event: FormEvent) => {
    event.preventDefault();
    if (disabled || !name.trim() || !folder.trim()) return;
    const result = await study.run('add_subject', {
      name: name.trim(),
      folder: folder.trim(),
    });
    if (result?.ok) {
      setName('');
      setFolder('');
    }
  };

  const addUnit = async (subject: StudySubject, title: string, file: string) => {
    const result = await study.run('add_unit', {
      subject_id: subject.id,
      title,
      file,
    });
    if (result?.ok && result.conversation) {
      onConversationCreated(result.conversation);
    }
  };

  const deleteUnit = async (subject: StudySubject, unit: StudyUnit) => {
    const result = await study.run('delete_unit', {
      subject_id: subject.id,
      unit_id: unit.id,
    });
    if (result?.ok) {
      const removed = result.removed_conversation_ids ?? [unit.conversation_id];
      onConversationsRemoved(removed.filter(Boolean));
    }
  };

  const deleteSubject = async (subject: StudySubject) => {
    const result = await study.run('delete_subject', { subject_id: subject.id });
    if (result?.ok) {
      const removed =
        result.removed_conversation_ids ??
        (subject.units ?? []).map((unit) => unit.conversation_id).filter(Boolean);
      onConversationsRemoved(removed);
    }
  };

  const restoreSidebarButton = (
    <button
      type="button"
      onClick={toggleSidebar}
      aria-label="Show study subjects"
      aria-controls="study-subjects-sidebar"
      title="Show study subjects"
      className="grid h-7 w-7 shrink-0 place-items-center rounded-lg text-ink-3 transition-colors hover:bg-surface-2 hover:text-ink active:scale-95"
    >
      <PanelLeftOpen className="h-3.5 w-3.5" />
    </button>
  );

  return (
    <div className="flex h-full min-h-0 min-w-0 flex-1">
      {!sidebarCollapsed && (
      <aside
        id="study-subjects-sidebar"
        aria-label="Study subjects"
        className="flex w-[292px] max-w-[42vw] shrink-0 flex-col border-r border-line bg-surface"
      >
        <div className="flex items-start gap-2.5 border-b border-line px-3.5 py-3">
          <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg border border-gold/30 bg-gold/[0.06] text-gold">
            <BookOpen className="h-4 w-4" />
          </span>
          <div className="min-w-0 flex-1">
            <h2 className="font-display text-[13px] font-semibold text-ink">Study</h2>
            <p className="mt-0.5 text-[11px] leading-snug text-ink-3">
              Folder-linked subjects and unit subchats.
            </p>
          </div>
          <button
            type="button"
            onClick={toggleSidebar}
            aria-label="Collapse study subjects"
            aria-controls="study-subjects-sidebar"
            title="Hide study subjects"
            className="grid h-7 w-7 shrink-0 place-items-center rounded-lg text-ink-3 transition-colors hover:bg-surface-2 hover:text-ink active:scale-95"
          >
            <PanelLeftClose className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            onClick={() => void study.refresh()}
            disabled={study.loading || isMock}
            aria-label="Refresh study subjects"
            title="Refresh study subjects"
            className="grid h-7 w-7 shrink-0 place-items-center rounded-lg text-ink-3 transition-colors hover:bg-surface-2 hover:text-ink disabled:cursor-not-allowed disabled:opacity-45"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${study.loading ? 'animate-spin' : ''}`} />
          </button>
        </div>

        <div className="scroll-stable min-h-0 flex-1 space-y-2.5 overflow-y-auto px-3 py-3">
          {isMock && (
            <div className="rounded-xl border border-gold/25 bg-gold/[0.08] px-3 py-2.5 text-[11.5px] leading-relaxed text-ink-2">
              Browser preview mock — study workspaces need the desktop app and the local runtime.
            </div>
          )}

          {study.error && (
            <div
              role="alert"
              className="flex items-start gap-2 rounded-xl border border-danger/20 bg-danger/[0.08] px-3 py-2 text-[11.5px] leading-relaxed text-danger"
            >
              <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
              <span className="min-w-0 flex-1 break-words">{study.error}</span>
            </div>
          )}

          {study.notice && (
            <div
              role="status"
              className={`flex items-start gap-2 rounded-xl border px-3 py-2 text-[11.5px] leading-relaxed ${
                study.notice.ok
                  ? 'border-line bg-surface-2/70 text-ink-2'
                  : 'border-danger/20 bg-danger/[0.08] text-danger'
              }`}
            >
              {study.notice.ok ? (
                <CircleDot className="mt-0.5 h-3.5 w-3.5 shrink-0 text-gold" />
              ) : (
                <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
              )}
              <span className="min-w-0 flex-1 whitespace-pre-wrap break-words">
                {study.notice.text}
              </span>
            </div>
          )}

          {study.loading && !state ? (
            <p className="flex items-center gap-2 px-1 text-[12px] text-ink-3">
              <Loader2 className="h-3.5 w-3.5 animate-spin" /> Loading subjects…
            </p>
          ) : subjects.length === 0 ? (
            <div className="flex flex-col items-center gap-2 rounded-xl border border-dashed border-line-strong/70 px-3.5 py-5 text-center text-[11.5px] leading-relaxed text-ink-3">
              <BookOpen className="h-4 w-4 text-ink-3/80" />
              <span>
                No subjects yet. Link a folder below; every unit subchat can read and write inside
                that folder.
              </span>
            </div>
          ) : (
            subjects.map((subject) => (
              <SubjectRow
                key={subject.id}
                subject={subject}
                selectedConversationId={selectedConversationId}
                busy={study.busy}
                isMock={isMock}
                onSelectUnit={onSelectUnit}
                onDeleteSubject={(item) => void deleteSubject(item)}
                onAddUnit={(item, title, file) => void addUnit(item, title, file)}
                onDeleteUnit={(item, unit) => void deleteUnit(item, unit)}
              />
            ))
          )}

          <form
            onSubmit={(event) => void submitSubject(event)}
            className="rounded-2xl border border-line bg-surface-2/45 p-3"
          >
            <h3 className="text-[12px] font-semibold text-ink">Add a subject</h3>
            <p className="mt-0.5 text-[11px] leading-relaxed text-ink-3">
              Link a subject heading to a folder on this PC.
            </p>
            <input
              type="text"
              value={name}
              onChange={(event) => setName(event.target.value)}
              placeholder="Subject name"
              aria-label="Subject name"
              disabled={disabled}
              className="mt-2.5 h-9 w-full rounded-lg border border-line bg-bg/50 px-2.5 text-[12px] text-ink outline-none transition-colors placeholder:text-ink-3/70 focus:border-line-strong focus:ring-2 focus:ring-gold/10 disabled:opacity-50"
            />
            <input
              type="text"
              value={folder}
              onChange={(event) => setFolder(event.target.value)}
              placeholder="Folder path"
              aria-label="Subject folder"
              disabled={disabled}
              className="mt-2 h-9 w-full rounded-lg border border-line bg-bg/50 px-2.5 text-[12px] text-ink outline-none transition-colors placeholder:text-ink-3/70 focus:border-line-strong focus:ring-2 focus:ring-gold/10 disabled:opacity-50"
            />
            <button
              type="submit"
              disabled={disabled || !name.trim() || !folder.trim()}
              className="mt-2 h-9 w-full rounded-lg border border-gold/35 bg-gold/10 px-3 text-[12px] font-medium text-gold transition-colors hover:bg-gold/15 disabled:cursor-not-allowed disabled:opacity-45"
            >
              Add subject
            </button>
          </form>
        </div>
      </aside>
      )}

      <div className="flex min-h-0 min-w-0 flex-1 flex-col">
        {sidebarCollapsed && !activeUnit && (
          <div className="flex h-9 shrink-0 items-center border-b border-line/80 bg-surface/70 px-2.5">
            {restoreSidebarButton}
          </div>
        )}
        {selectedConversationId && children ? (
          <>
            {activeUnit && (
              <StudyContextBar
                subject={activeUnit.subject}
                unit={activeUnit.unit}
                leading={sidebarCollapsed ? restoreSidebarButton : undefined}
              />
            )}
            <div className="flex min-h-0 flex-1">{children}</div>
          </>
        ) : (
          <div className="flex flex-1 items-center justify-center px-6">
            <div className="max-w-sm text-center">
              <span className="mx-auto grid h-11 w-11 place-items-center rounded-2xl border border-gold/25 bg-gold/[0.06] text-gold/80">
                <BookOpen className="h-4 w-4" />
              </span>
              <h3 className="mt-3 font-display text-[15px] font-semibold text-ink">
                Choose a unit subchat
              </h3>
              <p className="mt-1.5 text-[12px] leading-relaxed text-ink-3">
                Pick a unit on the left, or add one to a subject. Its chat stays inside this Study
                area and uses the subject folder as its read/write workspace.
              </p>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

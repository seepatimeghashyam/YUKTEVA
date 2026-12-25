import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { NavRail } from './NavRail';
import { ChatView } from './ChatView';
import { Composer } from './Composer';
import { ContextMeter, latestContextUsage } from './ContextMeter';
import { ConversationSidebar } from './ConversationSidebar';
import { MessageItem } from './MessageItem';
import { SettingsView } from './SettingsView';
import { StudyView } from './StudyView';
import {
  backend,
  type Message,
  type MessageUsage,
  type RuntimeHealth,
  type VoiceStatus,
} from '../lib/backend';
import { clearAttachmentUrlCache } from '../lib/attachmentCache';
import type { RuntimeStatus } from '../lib/runtime';
import type { RuntimeSettingsController } from '../lib/useRuntimeSettings';
import type { StudyController } from '../lib/useStudy';
import { STUDY_SIDEBAR_STORAGE_KEY } from '../lib/studySidebar';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  clearAttachmentUrlCache();
  window.localStorage.removeItem('yukteva:downscale-large-images');
  window.localStorage.removeItem(STUDY_SIDEBAR_STORAGE_KEY);
});

describe('NavRail', () => {
  it('reflects the active agent and emits navigation intents', () => {
    const onSelectAgent = vi.fn();
    const onToggleStudy = vi.fn();
    const onToggleSettings = vi.fn();
    const onToggleTheme = vi.fn();

    render(
      <NavRail
        activeAgent="parth"
        onSelectAgent={onSelectAgent}
        section="chat"
        onToggleStudy={onToggleStudy}
        onToggleSettings={onToggleSettings}
        theme="dark"
        onToggleTheme={onToggleTheme}
      />,
    );

    const parth = screen.getByRole('button', { name: /Switch to PARTH/ });
    const nala = screen.getByRole('button', { name: /Switch to NALA/ });
    expect(parth.getAttribute('aria-pressed')).toBe('true');
    expect(nala.getAttribute('aria-pressed')).toBe('false');

    fireEvent.click(nala);
    expect(onSelectAgent).toHaveBeenCalledWith('nala');

    fireEvent.click(screen.getByRole('button', { name: /Ivory light theme/i }));
    expect(onToggleTheme).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole('button', { name: /Open study/i }));
    expect(onToggleStudy).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole('button', { name: /Open settings/i }));
    expect(onToggleSettings).toHaveBeenCalledTimes(1);
  });
});

describe('MessageItem', () => {
  it('renders partial reply text and the error detail distinctly', () => {
    render(
      <MessageItem
        agent="parth"
        message={{
          id: 'a-1',
          role: 'assistant',
          content: 'Partial answer before the failure.',
          status: 'error',
          error: 'Connection lost',
          attachments: [],
          created_at: 100,
          toolCalls: [],
          approvals: [],
          statusText: null,
        }}
      />,
    );
    expect(screen.getByText('Partial answer before the failure.')).toBeTruthy();
    expect(screen.getByRole('alert').textContent).toContain('Connection lost');
  });

  it('shows subtle per-message token usage only when reported', () => {
    const message: Message = {
      id: 'a-usage',
      role: 'assistant',
      content: 'Answer',
      status: 'done',
      attachments: [],
      created_at: 100,
      toolCalls: [],
      approvals: [],
      statusText: null,
      usage: {
        prompt_tokens: 6200,
        completion_tokens: 340,
        context_limit: 32768,
        remaining_tokens: 26568,
        percent: 18.9,
        estimated: false,
        model: 'qwen3.5-9b-text',
      },
    };
    const { unmount } = render(<MessageItem agent="parth" message={message} />);
    expect(screen.getByText(/6\.2k in/)).toBeTruthy();
    expect(screen.getByText(/340 out/)).toBeTruthy();
    unmount();

    render(
      <MessageItem
        agent="parth"
        message={{
          id: 'a-no-usage',
          role: 'assistant',
          content: 'Answer',
          status: 'done',
          attachments: [],
          created_at: 100,
          toolCalls: [],
          approvals: [],
          statusText: null,
        }}
      />,
    );
    expect(screen.queryByText(/ in · /)).toBeNull();
  });
});

describe('ContextMeter', () => {
  const baseUsage: MessageUsage = {
    prompt_tokens: 6200,
    completion_tokens: 340,
    context_limit: 32768,
    remaining_tokens: 26568,
    percent: 18.9,
    estimated: false,
    model: 'qwen3.5-9b-text',
  };

  it('renders used/limit tokens and exposes remaining tokens accessibly', () => {
    render(<ContextMeter usage={baseUsage} />);
    const meter = screen.getByRole('meter');
    expect(meter.getAttribute('aria-valuenow')).toBe('19');
    expect(meter.getAttribute('data-tone')).toBe('normal');
    expect(meter.getAttribute('aria-label')).toContain('26,568 remaining');
    expect(screen.getByText('19%')).toBeTruthy();
    expect(screen.getByText('6.2k / 32.8k')).toBeTruthy();
  });

  it('marks estimated and high-occupancy usage distinctly', () => {
    const { rerender } = render(
      <ContextMeter usage={{ ...baseUsage, estimated: true }} />,
    );
    expect(screen.getByText('~19%')).toBeTruthy();
    expect(screen.getByText('~6.2k / 32.8k')).toBeTruthy();
    expect(screen.getByRole('meter').getAttribute('aria-label')).toContain('estimated');

    rerender(
      <ContextMeter
        usage={{ ...baseUsage, percent: 82, prompt_tokens: 26870, remaining_tokens: 5898 }}
      />,
    );
    expect(screen.getByRole('meter').getAttribute('data-tone')).toBe('warn');

    rerender(
      <ContextMeter
        usage={{ ...baseUsage, percent: 96, prompt_tokens: 31457, remaining_tokens: 1311 }}
      />,
    );
    expect(screen.getByRole('meter').getAttribute('data-tone')).toBe('danger');
  });

  it('picks usage from the latest assistant reply that reported it', () => {
    const user: Message = {
      id: 'u',
      role: 'user',
      content: 'hi',
      status: 'done',
      attachments: [],
      created_at: 1,
    };
    const assistant: Message = {
      id: 'a',
      role: 'assistant',
      content: 'hi',
      status: 'done',
      attachments: [],
      created_at: 2,
      usage: baseUsage,
    };
    const newerWithoutUsage: Message = {
      ...assistant,
      id: 'a-2',
      created_at: 3,
      usage: undefined,
    };
    expect(latestContextUsage([user])).toBeNull();
    expect(latestContextUsage([user, assistant])).toEqual(baseUsage);
    expect(latestContextUsage([user, assistant, newerWithoutUsage])).toEqual(baseUsage);
  });
});

describe('Composer', () => {
  it('sends trimmed text on Enter and keeps Shift+Enter for new lines', async () => {
    const onSend = vi.fn().mockResolvedValue(undefined);
    render(<Composer agent="parth" isStreaming={false} onSend={onSend} />);

    const input = screen.getByRole('textbox') as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: '  hello parth  ' } });

    fireEvent.keyDown(input, { key: 'Enter', shiftKey: true });
    expect(onSend).not.toHaveBeenCalled();

    fireEvent.keyDown(input, { key: 'Enter' });
    expect(onSend).toHaveBeenCalledWith('hello parth');
    await vi.waitFor(() => expect(input.value).toBe(''));
  });

  it('does not send while a reply is streaming', () => {
    const onSend = vi.fn();
    const onStop = vi.fn();
    render(<Composer agent="nala" isStreaming onSend={onSend} onStop={onStop} />);

    const input = screen.getByRole('textbox') as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: 'blocked while streaming' } });
    fireEvent.keyDown(input, { key: 'Enter' });

    expect(onSend).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: /Send message/i })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /Stop reply/i }));
    expect(onStop).toHaveBeenCalledTimes(1);
    expect(screen.getByText(/NALA is replying/i)).toBeTruthy();
  });

  it('explains honestly when the local speech model is missing', () => {
    const onTranscribe = vi.fn();
    const onOpenVoiceSettings = vi.fn();
    render(
      <Composer
        agent="parth"
        isStreaming={false}
        onSend={() => {}}
        voiceStatus={unavailableVoice()}
        onTranscribe={onTranscribe}
        onOpenVoiceSettings={onOpenVoiceSettings}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: /Voice input needs/i }));
    expect(screen.getByRole('alert').textContent).toMatch(/speech-to-text model is not installed/i);
    expect(onTranscribe).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Voice settings' }));
    expect(onOpenVoiceSettings).toHaveBeenCalledTimes(1);
  });
});

describe('MessageItem read aloud', () => {
  it('asks to speak a completed reply and stops while playing', () => {
    const onSpeak = vi.fn();
    const onStopSpeaking = vi.fn();
    const message: Message = {
      id: 'a-speak',
      role: 'assistant',
      content: 'Hello from the local voice.',
      status: 'done',
      attachments: [],
      created_at: 100,
    };

    const { rerender } = render(
      <MessageItem
        agent="parth"
        message={message}
        onSpeak={onSpeak}
        onStopSpeaking={onStopSpeaking}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: 'Read reply aloud' }));
    expect(onSpeak).toHaveBeenCalledWith('a-speak', 'Hello from the local voice.');

    rerender(
      <MessageItem
        agent="parth"
        message={message}
        onSpeak={onSpeak}
        onStopSpeaking={onStopSpeaking}
        speechPhase="playing"
      />,
    );
    fireEvent.click(screen.getByRole('button', { name: 'Stop reading aloud' }));
    expect(onStopSpeaking).toHaveBeenCalledTimes(1);
  });
});

describe('ChatView speech notice', () => {
  it('shows a dismissible notice when a spoken reply was truncated', () => {
    const onDismissSpeechNotice = vi.fn();
    render(
      <ChatView
        agent="parth"
        conversation={null}
        status="ready"
        connectionError={null}
        sendError={null}
        notice={null}
        speechNotice="This reply is longer than the 4000-character speech limit; only the beginning was read aloud."
        hydrating={false}
        isMock={false}
        health={null}
        stoppingMessageIds={new Set()}
        onDismissSendError={() => {}}
        onDismissNotice={() => {}}
        onDismissSpeechNotice={onDismissSpeechNotice}
        onSend={() => {}}
        onStop={() => {}}
        onResolveApproval={() => {}}
        onRetryConnection={() => {}}
        onOpenSettings={() => {}}
        voiceStatus={null}
        voiceSpeech={null}
        speechError={null}
        onTranscribe={async () => ({ text: '' })}
        onSpeak={() => {}}
        onStopSpeaking={() => {}}
        onDismissSpeechError={() => {}}
      />,
    );

    const status = screen.getByRole('status');
    expect(status.textContent).toMatch(/4000-character speech limit/i);
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss speech notice' }));
    expect(onDismissSpeechNotice).toHaveBeenCalledTimes(1);
  });
});

describe('SettingsView voice', () => {
  const baseProps = {
    theme: 'dark' as const,
    onThemeChange: () => {},
    activeAgent: 'parth' as const,
    onSelectAgent: () => {},
    connectionStatus: 'ready' as const,
    connectionError: null,
    onRetryConnection: () => {},
    onBack: () => {},
    transportLabel: 'Local runtime bridge',
    runtime: readyRuntime(),
    runtimeError: null,
    runtimeRestarting: false,
    runtimeSupported: true,
    onRestartRuntime: () => {},
  };

  it('shows voice model status and starts on-demand installs', () => {
    const onInstallVoice = vi.fn();
    const onToggleAutoRead = vi.fn();
    render(
      <SettingsView
        {...baseProps}
        isMock={false}
        voice={unavailableVoice()}
        autoRead={false}
        onInstallVoice={onInstallVoice}
        onToggleAutoRead={onToggleAutoRead}
      />,
    );

    expect(screen.getByText('Speech to text')).toBeTruthy();
    expect(screen.getByText('Moonshine tiny.en (quantized)')).toBeTruthy();
    expect(screen.getAllByText('Not installed').length).toBeGreaterThanOrEqual(2);

    const installButtons = screen.getAllByRole('button', { name: 'Install' });
    expect(installButtons.length).toBe(2);
    fireEvent.click(installButtons[0]);
    expect(onInstallVoice).toHaveBeenCalledWith('stt');

    fireEvent.click(
      screen.getByRole('switch', { name: /Read new replies aloud automatically/i }),
    );
    expect(onToggleAutoRead).toHaveBeenCalledWith(true);
  });

  it('marks voice as desktop-only in the browser preview', () => {
    render(<SettingsView {...baseProps} isMock />);
    expect(screen.getByText('Desktop app only')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /Install/i })).toBeNull();
  });
});

describe('ConversationSidebar delete and collapse', () => {
  const conversations = [
    {
      id: 'c-1',
      title: 'First chat',
      agent: 'parth' as const,
      messages: [],
      created_at: 100,
      updated_at: 200,
      preview: 'Hello',
      message_count: 0,
    },
    {
      id: 'c-2',
      title: 'Second chat',
      agent: 'parth' as const,
      messages: [],
      created_at: 100,
      updated_at: 150,
      preview: 'World',
      message_count: 0,
    },
  ];

  it('asks for confirmation before deleting and toggles collapse', async () => {
    const onDelete = vi.fn().mockResolvedValue(undefined);
    const onToggleCollapse = vi.fn();
    const onSelect = vi.fn();
    const { rerender } = render(
      <ConversationSidebar
        agent="parth"
        conversations={conversations}
        activeId="c-1"
        status="ready"
        isMock={false}
        onSelect={onSelect}
        onNew={() => {}}
        onDelete={onDelete}
        onToggleCollapse={onToggleCollapse}
        onOpenSettings={() => {}}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: 'Delete conversation: Second chat' }));
    expect(screen.getByRole('group', { name: /Confirm deleting Second chat/ })).toBeTruthy();
    expect(onDelete).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(onDelete).toHaveBeenCalledWith('c-2'));
    expect(onSelect).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Collapse sidebar' }));
    expect(onToggleCollapse).toHaveBeenCalledTimes(1);

    rerender(
      <ConversationSidebar
        agent="parth"
        conversations={conversations}
        activeId="c-1"
        status="ready"
        isMock={false}
        collapsed
        onSelect={onSelect}
        onNew={() => {}}
        onDelete={onDelete}
        onToggleCollapse={onToggleCollapse}
        onOpenSettings={() => {}}
      />,
    );
    fireEvent.click(screen.getByRole('button', { name: 'Expand sidebar' }));
    expect(onToggleCollapse).toHaveBeenCalledTimes(2);
  });
});

describe('ConversationSidebar rename, export and import', () => {
  const conversations = [
    {
      id: 'c-1',
      title: 'First chat',
      agent: 'parth' as const,
      messages: [],
      created_at: 100,
      updated_at: 200,
      preview: 'Hello',
      message_count: 0,
    },
  ];

  function renderSidebar(overrides: Partial<Parameters<typeof ConversationSidebar>[0]> = {}) {
    return render(
      <ConversationSidebar
        agent="parth"
        conversations={conversations}
        activeId="c-1"
        status="ready"
        isMock={false}
        onSelect={() => {}}
        onNew={() => {}}
        onOpenSettings={() => {}}
        {...overrides}
      />,
    );
  }

  it('renames a conversation inline and supports Escape to cancel', async () => {
    const onRename = vi.fn().mockResolvedValue(undefined);
    renderSidebar({ onRename });

    fireEvent.click(screen.getByRole('button', { name: 'Rename conversation: First chat' }));
    const input = screen.getByRole('textbox', { name: 'New title for First chat' });
    expect((input as HTMLInputElement).value).toBe('First chat');

    fireEvent.change(input, { target: { value: '  Renamed chat  ' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save conversation title' }));
    await waitFor(() => expect(onRename).toHaveBeenCalledWith('c-1', 'Renamed chat'));
    await waitFor(() =>
      expect(screen.queryByRole('textbox', { name: 'New title for First chat' })).toBeNull(),
    );

    fireEvent.click(screen.getByRole('button', { name: 'Rename conversation: First chat' }));
    const again = screen.getByRole('textbox', { name: 'New title for First chat' });
    fireEvent.keyDown(again, { key: 'Escape' });
    expect(screen.queryByRole('textbox', { name: 'New title for First chat' })).toBeNull();
  });

  it('refuses to save an empty title and surfaces rename failures', async () => {
    const onRename = vi.fn().mockRejectedValue(new Error('network down'));
    renderSidebar({ onRename });

    fireEvent.click(screen.getByRole('button', { name: 'Rename conversation: First chat' }));
    const input = screen.getByRole('textbox', { name: 'New title for First chat' });
    fireEvent.change(input, { target: { value: '   ' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save conversation title' }));
    expect(screen.getByRole('alert').textContent).toContain('cannot be empty');
    expect(onRename).not.toHaveBeenCalled();

    fireEvent.change(input, { target: { value: 'Will fail' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save conversation title' }));
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('network down'));
    expect(onRename).toHaveBeenCalledWith('c-1', 'Will fail');
  });

  it('exports conversations and imports a validated JSON file', async () => {
    const onExport = vi.fn().mockResolvedValue(undefined);
    const onImport = vi.fn().mockResolvedValue(undefined);
    const { container } = renderSidebar({ onExport, onImport });

    fireEvent.click(screen.getByRole('button', { name: 'Export conversations' }));
    await waitFor(() => expect(onExport).toHaveBeenCalledTimes(1));

    const input = container.querySelector('input[type="file"]') as HTMLInputElement;
    expect(input).not.toBeNull();
    const bundle = {
      version: 1,
      conversations: [{ agent: 'parth', title: 'Imported', messages: [] }],
    };
    const file = {
      name: 'export.json',
      text: async () => JSON.stringify(bundle),
    } as unknown as File;
    fireEvent.change(input, { target: { files: [file] } });
    await waitFor(() => expect(onImport).toHaveBeenCalledTimes(1));
    expect(onImport.mock.calls[0][0]).toMatchObject({
      version: 1,
      conversations: [{ agent: 'parth', title: 'Imported', messages: [] }],
    });
    expect(input.value).toBe('');
  });

  it('shows an honest error for invalid import files', async () => {
    const onImport = vi.fn();
    const { container } = renderSidebar({ onImport });
    const input = container.querySelector('input[type="file"]') as HTMLInputElement;
    const file = {
      name: 'broken.json',
      text: async () => '{not json',
    } as unknown as File;
    fireEvent.change(input, { target: { files: [file] } });
    await waitFor(() =>
      expect(screen.getByRole('alert').textContent).toContain('not valid JSON'),
    );
    expect(onImport).not.toHaveBeenCalled();
  });
});

describe('Composer image attachments', () => {
  it('uploads a selected image and sends it even with empty text', async () => {
    const attachment = { id: 'img-1', kind: 'image', name: 'photo.png' };
    const onAttachFile = vi.fn().mockResolvedValue({
      ok: true,
      attachment,
      url: '/v1/attachments/img-1',
    });
    const onSend = vi.fn().mockResolvedValue(undefined);
    const { container } = render(
      <Composer
        agent="parth"
        isStreaming={false}
        onSend={onSend}
        onAttachFile={onAttachFile}
      />,
    );

    const input = container.querySelector('input[type="file"]') as HTMLInputElement;
    const file = new File([new Uint8Array([1, 2, 3])], 'photo.png', { type: 'image/png' });
    fireEvent.change(input, { target: { files: [file] } });
    await waitFor(() => expect(screen.getByText('photo.png')).toBeTruthy());
    expect(onAttachFile).toHaveBeenCalledWith(file);

    const send = screen.getByRole('button', { name: 'Send message to PARTH' });
    expect((send as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(send);
    await waitFor(() => expect(onSend).toHaveBeenCalledWith('', [attachment]));
  });

  it('explains why an unsupported file was not attached', async () => {
    const onAttachFile = vi.fn();
    const { container } = render(
      <Composer
        agent="parth"
        isStreaming={false}
        onSend={() => {}}
        onAttachFile={onAttachFile}
      />,
    );
    const input = container.querySelector('input[type="file"]') as HTMLInputElement;
    fireEvent.change(input, {
      target: { files: [new File(['hello'], 'notes.txt', { type: 'text/plain' })] },
    });
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toMatch(/Only images can be attached/i);
    expect(onAttachFile).not.toHaveBeenCalled();
  });

  it('toggles and persists optional image downscaling', () => {
    render(
      <Composer
        agent="parth"
        isStreaming={false}
        isMock={false}
        onSend={() => {}}
        onAttachFile={vi.fn()}
      />,
    );
    const toggle = screen.getByRole('button', {
      name: 'Downscale large images before upload',
    });
    expect(toggle.getAttribute('aria-pressed')).toBe('true');
    fireEvent.click(toggle);
    expect(toggle.getAttribute('aria-pressed')).toBe('false');
    expect(window.localStorage.getItem('yukteva:downscale-large-images')).toBe('0');
  });
});

describe('MessageItem attachments', () => {
  it('loads cached authenticated thumbnails, opens a preview, and revokes on cache clear', async () => {
    const getAttachment = vi.spyOn(backend, 'getAttachment').mockResolvedValue({
      blob: new Blob(['image-bytes'], { type: 'image/png' }),
      mime: 'image/png',
      bytes: 11,
    });
    const createObjectURL = vi.fn(() => 'blob:mock-image');
    const revokeObjectURL = vi.fn();
    const descriptor = Object.getOwnPropertyDescriptor(URL, 'createObjectURL');
    const revokeDescriptor = Object.getOwnPropertyDescriptor(URL, 'revokeObjectURL');
    Object.defineProperty(URL, 'createObjectURL', {
      value: createObjectURL,
      configurable: true,
      writable: true,
    });
    Object.defineProperty(URL, 'revokeObjectURL', {
      value: revokeObjectURL,
      configurable: true,
      writable: true,
    });

    try {
      const message: Message = {
        id: 'u-image',
        role: 'user',
        content: '',
        status: 'done',
        attachments: [{ id: 'img-1', kind: 'image', name: 'photo.png' }],
        created_at: 100,
      };
      const { unmount } = render(<MessageItem agent="parth" message={message} />);
      const thumb = await screen.findByRole('button', { name: 'Open image photo.png' });
      expect(screen.getByRole('img', { name: 'photo.png' })).toBeTruthy();
      fireEvent.click(thumb);
      expect(screen.getByRole('dialog', { name: 'Image preview: photo.png' })).toBeTruthy();
      fireEvent.keyDown(window, { key: 'Escape' });
      expect(screen.queryByRole('dialog')).toBeNull();
      unmount();
      expect(revokeObjectURL).not.toHaveBeenCalled();

      const remounted = render(<MessageItem agent="parth" message={message} />);
      expect(await screen.findByRole('img', { name: 'photo.png' })).toBeTruthy();
      expect(getAttachment).toHaveBeenCalledTimes(1);
      expect(createObjectURL).toHaveBeenCalledTimes(1);
      remounted.unmount();

      clearAttachmentUrlCache();
      expect(revokeObjectURL).toHaveBeenCalledWith('blob:mock-image');
    } finally {
      if (descriptor) Object.defineProperty(URL, 'createObjectURL', descriptor);
      else delete (URL as unknown as Record<string, unknown>).createObjectURL;
      if (revokeDescriptor) Object.defineProperty(URL, 'revokeObjectURL', revokeDescriptor);
      else delete (URL as unknown as Record<string, unknown>).revokeObjectURL;
    }
  });

  it('falls back to a filename chip when the image cannot be loaded', async () => {
    vi.spyOn(backend, 'getAttachment').mockRejectedValue(new Error('mock_preview'));
    render(
      <MessageItem
        agent="parth"
        message={{
          id: 'u-image-failed',
          role: 'user',
          content: 'Describe this',
          status: 'done',
          attachments: [{ id: 'img-2', kind: 'image', name: 'diagram.png' }],
          created_at: 100,
        }}
      />,
    );
    expect(await screen.findByText('diagram.png')).toBeTruthy();
    expect(screen.queryByRole('img', { name: 'diagram.png' })).toBeNull();
  });
});

function makeStudyController(overrides: Partial<StudyController> = {}): StudyController {
  return {
    state: {
      ok: true,
      subjects: [
        {
          id: 'study-bio',
          name: 'Biology',
          folder: 'C:/Biology',
          folder_exists: true,
          created_at: 1,
          updated_at: 2,
          units: [
            {
              id: 'unit-cells',
              title: 'Cells',
              file: 'C:/Biology/cells.md',
              file_exists: true,
              conversation_id: 'conv-cells',
              created_at: 1,
              updated_at: 2,
            },
          ],
        },
      ],
    },
    loading: false,
    busy: false,
    error: null,
    notice: null,
    refresh: vi.fn().mockResolvedValue(undefined),
    run: vi.fn().mockResolvedValue(null),
    clearNotice: vi.fn(),
    ...overrides,
  };
}

describe('StudyView', () => {
  it('shows folder-linked subjects and units, and forwards actions', async () => {
    const onSelectUnit = vi.fn();
    const onConversationCreated = vi.fn();
    const onConversationsRemoved = vi.fn();
    const study = makeStudyController();
    study.run = vi.fn().mockImplementation(async (action: string) => {
      if (action === 'add_unit') {
        return {
          ok: true,
          message: 'Unit added.',
          conversation: {
            id: 'conv-new',
            title: 'Biology - Unit 2',
            agent: 'parth',
            messages: [],
            created_at: 3,
            updated_at: 3,
            study: { subject_id: 'study-bio', unit_id: 'unit-new' },
          },
        };
      }
      if (action === 'delete_unit') {
        return { ok: true, message: 'Unit deleted.', removed_conversation_ids: ['conv-cells'] };
      }
      if (action === 'add_subject') return { ok: true, message: 'Subject added.' };
      if (action === 'delete_subject') {
        return { ok: true, message: 'Subject deleted.', removed_conversation_ids: ['conv-cells'] };
      }
      return { ok: true, message: 'Done.' };
    });
    render(
      <StudyView
        study={study}
        selectedConversationId="conv-cells"
        onSelectUnit={onSelectUnit}
        onConversationCreated={onConversationCreated}
        onConversationsRemoved={onConversationsRemoved}
      >
        <div>unit chat slot</div>
      </StudyView>,
    );

    expect(screen.getByText('Biology')).toBeTruthy();
    expect(screen.getByText('C:/Biology')).toBeTruthy();
    expect(screen.getByText('Cells')).toBeTruthy();
    expect(screen.getByText('unit chat slot')).toBeTruthy();
    expect(screen.getByText('Biology · Cells')).toBeTruthy();
    expect(screen.getByText('Folder C:/Biology')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: /^Cells/ }));
    expect(onSelectUnit).toHaveBeenCalledWith(expect.objectContaining({ id: 'unit-cells' }));

    fireEvent.change(screen.getByLabelText('Unit title for Biology'), {
      target: { value: 'Unit 2' },
    });
    fireEvent.change(screen.getByLabelText('Unit file for Biology'), {
      target: { value: 'unit2.md' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Add unit' }));
    await waitFor(() =>
      expect(study.run).toHaveBeenCalledWith('add_unit', {
        subject_id: 'study-bio',
        title: 'Unit 2',
        file: 'unit2.md',
      }),
    );
    await waitFor(() => expect(onConversationCreated).toHaveBeenCalledWith(expect.objectContaining({ id: 'conv-new' })));

    fireEvent.click(screen.getByRole('button', { name: 'Delete unit Cells' }));
    await waitFor(() => expect(onConversationsRemoved).toHaveBeenCalledWith(['conv-cells']));

    fireEvent.change(screen.getByLabelText('Subject name'), { target: { value: 'Maths' } });
    fireEvent.change(screen.getByLabelText('Subject folder'), { target: { value: 'C:/Maths' } });
    fireEvent.click(screen.getByRole('button', { name: 'Add subject' }));
    await waitFor(() =>
      expect(study.run).toHaveBeenCalledWith('add_subject', {
        name: 'Maths',
        folder: 'C:/Maths',
      }),
    );

    fireEvent.click(screen.getByRole('button', { name: 'Delete subject Biology' }));
    await waitFor(() => expect(onConversationsRemoved).toHaveBeenCalledWith(['conv-cells']));
  });

  it('shows an empty state without a selected unit and missing-folder warnings', () => {
    const study = makeStudyController({
      state: {
        ok: true,
        subjects: [
          {
            id: 'study-missing',
            name: 'Missing',
            folder: 'C:/Gone',
            folder_exists: false,
            created_at: 1,
            updated_at: 2,
            units: [],
          },
        ],
      },
    });
    render(
      <StudyView
        study={study}
        selectedConversationId={null}
        onSelectUnit={() => {}}
        onConversationCreated={() => {}}
        onConversationsRemoved={() => {}}
      />,
    );
    expect(screen.getByText('Linked folder is missing on disk.')).toBeTruthy();
    expect(screen.getByText('No unit subchats yet.')).toBeTruthy();
    expect(screen.getByText('Choose a unit subchat')).toBeTruthy();
  });

  it('collapses the subject sidebar, keeps the unit pane full width, and persists state', () => {
    const study = makeStudyController();
    const renderView = () =>
      render(
        <StudyView
          study={study}
          selectedConversationId="conv-cells"
          onSelectUnit={() => {}}
          onConversationCreated={() => {}}
          onConversationsRemoved={() => {}}
        >
          <div>unit chat slot</div>
        </StudyView>,
      );

    const first = renderView();
    expect(screen.getByRole('complementary', { name: 'Study subjects' })).toBeTruthy();
    const collapse = screen.getByRole('button', { name: 'Collapse study subjects' });
    expect(collapse.tagName).toBe('BUTTON');
    fireEvent.click(collapse);

    expect(screen.queryByRole('complementary', { name: 'Study subjects' })).toBeNull();
    expect(screen.queryByLabelText('Subject name')).toBeNull();
    expect(screen.getByText('unit chat slot')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Show study subjects' }).tagName).toBe('BUTTON');
    expect(window.localStorage.getItem(STUDY_SIDEBAR_STORAGE_KEY)).toBe('1');
    first.unmount();

    renderView();
    expect(screen.queryByRole('complementary', { name: 'Study subjects' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Show study subjects' }));
    expect(screen.getByRole('complementary', { name: 'Study subjects' })).toBeTruthy();
    expect(window.localStorage.getItem(STUDY_SIDEBAR_STORAGE_KEY)).toBe('0');
  });

  it('keeps the restore control available when no unit is selected', () => {
    window.localStorage.setItem(STUDY_SIDEBAR_STORAGE_KEY, '1');
    const study = makeStudyController();
    render(
      <StudyView
        study={study}
        selectedConversationId={null}
        onSelectUnit={() => {}}
        onConversationCreated={() => {}}
        onConversationsRemoved={() => {}}
      />,
    );
    expect(screen.queryByRole('complementary', { name: 'Study subjects' })).toBeNull();
    expect(screen.getByText('Choose a unit subchat')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Show study subjects' }));
    expect(screen.getByRole('complementary', { name: 'Study subjects' })).toBeTruthy();
  });

  it('is honest and disabled in the browser preview', () => {
    const study = makeStudyController({ state: { ok: true, subjects: [] } });
    render(
      <StudyView
        study={study}
        isMock
        selectedConversationId={null}
        onSelectUnit={() => {}}
        onConversationCreated={() => {}}
        onConversationsRemoved={() => {}}
      />,
    );
    expect(screen.getByText(/Browser preview mock/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText('Subject name'), { target: { value: 'Maths' } });
    fireEvent.change(screen.getByLabelText('Subject folder'), { target: { value: 'C:/Maths' } });
    expect((screen.getByRole('button', { name: 'Add subject' }) as HTMLButtonElement).disabled).toBe(true);
  });
});

describe('SettingsView model and runtime controls', () => {
  const baseProps = {
    theme: 'dark' as const,
    onThemeChange: () => {},
    activeAgent: 'parth' as const,
    onSelectAgent: () => {},
    connectionStatus: 'ready' as const,
    connectionError: null,
    onRetryConnection: () => {},
    onBack: () => {},
    transportLabel: 'Local runtime bridge',
    runtime: readyRuntime(),
    runtimeError: null,
    runtimeRestarting: false,
    runtimeSupported: true,
    onRestartRuntime: () => {},
  };

  function makeModelSettings(
    overrides: Partial<RuntimeSettingsController> = {},
  ): RuntimeSettingsController {
    return {
      models: {
        ok: true,
        models: [
          { name: 'qwen3.5-9b-text', size: 6_400_000_000, params: '9B', family: 'qwen3' },
          { name: 'llama3.2:3b', size: 2_000_000_000, params: '3B', family: 'llama' },
        ],
        current: 'qwen3.5-9b-text',
      },
      settings: { ok: true, tools: true, think: false, model: 'qwen3.5-9b-text' },
      loading: false,
      busy: null,
      error: null,
      message: null,
      refresh: vi.fn().mockResolvedValue(undefined),
      selectModel: vi.fn().mockResolvedValue(undefined),
      unloadModel: vi.fn().mockResolvedValue(undefined),
      updateSettings: vi.fn().mockResolvedValue(undefined),
      clearMessage: vi.fn(),
      ...overrides,
    };
  }

  it('selects a model, toggles tools and thinking, and unloads', () => {
    const modelSettings = makeModelSettings();
    render(
      <SettingsView {...baseProps} isMock={false} modelSettings={modelSettings} />,
    );

    const select = screen.getByRole('combobox', {
      name: 'Active PARTH model',
    }) as HTMLSelectElement;
    expect(select.value).toBe('qwen3.5-9b-text');
    const useButton = screen.getByRole('button', { name: 'Use model' }) as HTMLButtonElement;
    expect(useButton.disabled).toBe(true);

    fireEvent.change(select, { target: { value: 'llama3.2:3b' } });
    expect(useButton.disabled).toBe(false);
    fireEvent.click(useButton);
    expect(modelSettings.selectModel).toHaveBeenCalledWith('llama3.2:3b');

    fireEvent.click(screen.getByRole('switch', { name: 'Allow tools' }));
    expect(modelSettings.updateSettings).toHaveBeenCalledWith({ tools: false });
    fireEvent.click(screen.getByRole('switch', { name: 'Enable thinking' }));
    expect(modelSettings.updateSettings).toHaveBeenCalledWith({ think: true });

    fireEvent.click(screen.getByRole('button', { name: 'Unload model' }));
    expect(modelSettings.unloadModel).toHaveBeenCalledTimes(1);
  });

  it('surfaces errors and stays honest with no installed models', () => {
    const modelSettings = makeModelSettings({
      models: { ok: true, models: [], current: 'mock-preview (simulated)' },
      settings: { ok: true, tools: true, think: false, model: 'mock-preview (simulated)' },
      error: 'that model is not installed',
      message: 'Active model set to qwen3.5-9b-text.',
    });
    render(<SettingsView {...baseProps} isMock modelSettings={modelSettings} />);

    expect(screen.getByText(/model list is simulated/)).toBeTruthy();
    expect(screen.getByText(/Model switching is only available in the desktop app/)).toBeTruthy();
    expect(screen.getByText('Active model set to qwen3.5-9b-text.')).toBeTruthy();
    expect(screen.getByText('that model is not installed')).toBeTruthy();
  });
});

function readyRuntime(overrides: Partial<RuntimeStatus> = {}): RuntimeStatus {
  return {
    status: 'ready',
    endpoint: 'http://127.0.0.1:51234',
    port: 51234,
    pid: 4242,
    version: '0.4.0',
    protocolVersion: 1,
    phase: 4,
    mock: false,
    turnsAvailable: true,
    restartCount: 0,
    error: null,
    ...overrides,
  };
}

function readyHealth(overrides: Partial<RuntimeHealth> = {}): RuntimeHealth {
  return {
    status: 'ok',
    version: '0.4.0',
    protocol_version: 1,
    phase: 4,
    mock: false,
    turns_available: true,
    agents: {
      parth: { available: true, reason: 'ready', model: 'qwen3.5-9b-text' },
      nala: { available: true, reason: 'ready', model: 'ornith-1.5-9b-text' },
    },
    ...overrides,
  };
}

function unavailableVoice(overrides: Partial<VoiceStatus> = {}): VoiceStatus {
  return {
    tier: 'lightweight',
    engine: { name: 'sherpa-onnx', available: true, reason: 'ready', version: '2.0.3' },
    stt: {
      available: false,
      installed: false,
      reason: 'not_installed',
      model: 'moonshine-tiny-en-quantized',
      label: 'Moonshine tiny.en (quantized)',
      download_bytes: 29_858_559,
    },
    tts: {
      available: false,
      installed: false,
      reason: 'not_installed',
      model: 'piper-en_US-amy-low-int8',
      label: 'Piper en_US amy-low (int8)',
      download_bytes: 27_764_736,
    },
    install: {
      active: false,
      component: null,
      phase: 'idle',
      downloaded: 0,
      total: 0,
      percent: 0,
      current: null,
      error: null,
    },
    limits: { max_audio_seconds: 60, max_text_chars: 4000, sample_rate: 16000 },
    ...overrides,
  };
}

describe('SettingsView runtime sidecar', () => {
  it('shows the wired sidecar and per-agent runtime health', () => {
    const onRestartRuntime = vi.fn();
    render(
      <SettingsView
        theme="dark"
        onThemeChange={() => {}}
        activeAgent="parth"
        onSelectAgent={() => {}}
        connectionStatus="ready"
        connectionError={null}
        onRetryConnection={() => {}}
        onBack={() => {}}
        transportLabel="Local runtime bridge"
        isMock={false}
        health={readyHealth()}
        runtime={readyRuntime()}
        runtimeError={null}
        runtimeRestarting={false}
        runtimeSupported
        onRestartRuntime={onRestartRuntime}
      />,
    );

    expect(screen.getByText('Runtime sidecar')).toBeTruthy();
    expect(screen.getByText('http://127.0.0.1:51234')).toBeTruthy();
    expect(screen.getByText('v0.4.0')).toBeTruthy();
    expect(screen.getByText('Wired')).toBeTruthy();
    expect(screen.getByText('Runtime v0.4.0 · protocol v1 · phase 4')).toBeTruthy();
    expect(screen.getAllByText('qwen3.5-9b-text').length).toBeGreaterThan(0);
    expect(screen.getAllByText('ornith-1.5-9b-text').length).toBeGreaterThan(0);

    fireEvent.click(screen.getByRole('button', { name: /Restart runtime sidecar/i }));
    expect(onRestartRuntime).toHaveBeenCalledTimes(1);
  });

  it('shows why an agent is unavailable without presenting a mock reply', () => {
    render(
      <SettingsView
        theme="dark"
        onThemeChange={() => {}}
        activeAgent="parth"
        onSelectAgent={() => {}}
        connectionStatus="ready"
        connectionError={null}
        onRetryConnection={() => {}}
        onBack={() => {}}
        transportLabel="Local runtime bridge"
        isMock={false}
        health={readyHealth({
          turns_available: false,
          agents: {
            parth: {
              available: false,
              reason: 'import_failed',
              detail: 'PARTH import failed: missing model helper',
            },
            nala: { available: true, reason: 'ready', model: 'ornith-1.5-9b-text' },
          },
        })}
        runtime={readyRuntime({ turnsAvailable: false })}
        runtimeError={null}
        runtimeRestarting={false}
        runtimeSupported
        onRestartRuntime={() => {}}
      />,
    );

    expect(screen.getByText('PARTH import failed: missing model helper')).toBeTruthy();
    expect(screen.getByText(/Neither agent is available/i)).toBeTruthy();
  });

  it('shows persistence warnings reported by runtime health', () => {
    render(
      <SettingsView
        theme="dark"
        onThemeChange={() => {}}
        activeAgent="parth"
        onSelectAgent={() => {}}
        connectionStatus="ready"
        connectionError={null}
        onRetryConnection={() => {}}
        onBack={() => {}}
        transportLabel="Local runtime bridge"
        isMock={false}
        health={readyHealth({
          warnings: [
            'Study data was unreadable and preserved at study_subjects.json.corrupt-1.',
          ],
        })}
        runtime={readyRuntime()}
        runtimeError={null}
        runtimeRestarting={false}
        runtimeSupported
        onRestartRuntime={() => {}}
      />,
    );

    expect(
      screen.getByText(
        'Study data was unreadable and preserved at study_subjects.json.corrupt-1.',
      ),
    ).toBeTruthy();
  });

  it('surfaces a runtime health query failure honestly', () => {
    render(
      <SettingsView
        theme="dark"
        onThemeChange={() => {}}
        activeAgent="parth"
        onSelectAgent={() => {}}
        connectionStatus="ready"
        connectionError={null}
        onRetryConnection={() => {}}
        onBack={() => {}}
        transportLabel="Local runtime bridge"
        isMock={false}
        health={null}
        healthError="runtime_unavailable: runtime is restarting"
        runtime={readyRuntime()}
        runtimeError={null}
        runtimeRestarting={false}
        runtimeSupported
        onRestartRuntime={() => {}}
      />,
    );

    expect(screen.getByRole('alert').textContent).toContain(
      'Could not read runtime health: runtime_unavailable: runtime is restarting',
    );
  });

  it('surfaces a supervisor error with a restart action', () => {
    render(
      <SettingsView
        theme="dark"
        onThemeChange={() => {}}
        activeAgent="parth"
        onSelectAgent={() => {}}
        connectionStatus="ready"
        connectionError={null}
        onRetryConnection={() => {}}
        onBack={() => {}}
        transportLabel="Tauri command bridge"
        runtime={readyRuntime({
          status: 'error',
          endpoint: null,
          port: null,
          pid: null,
          error: 'Runtime failed 3 consecutive health checks.',
        })}
        runtimeError={null}
        runtimeRestarting={false}
        runtimeSupported
        onRestartRuntime={() => {}}
      />,
    );

    expect(screen.getByText('Runtime failed 3 consecutive health checks.')).toBeTruthy();
    const restart = screen.getByRole('button', { name: /Restart runtime sidecar/i });
    expect((restart as HTMLButtonElement).disabled).toBe(false);
  });
});

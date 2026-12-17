import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { NavRail } from './NavRail';
import { Composer } from './Composer';

afterEach(cleanup);

describe('NavRail', () => {
  it('reflects the active agent and emits navigation intents', () => {
    const onSelectAgent = vi.fn();
    const onToggleSettings = vi.fn();
    const onToggleTheme = vi.fn();

    render(
      <NavRail
        activeAgent="parth"
        onSelectAgent={onSelectAgent}
        section="chat"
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

    fireEvent.click(screen.getByRole('button', { name: /Open settings/i }));
    expect(onToggleSettings).toHaveBeenCalledTimes(1);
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
    render(<Composer agent="nala" isStreaming onSend={onSend} />);

    const input = screen.getByRole('textbox') as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: 'blocked while streaming' } });
    fireEvent.keyDown(input, { key: 'Enter' });

    expect(onSend).not.toHaveBeenCalled();
    expect(
      (screen.getByRole('button', { name: /NALA is replying/i }) as HTMLButtonElement).disabled,
    ).toBe(true);
  });
});

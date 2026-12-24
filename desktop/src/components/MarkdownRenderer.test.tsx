import { cleanup, render, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { MarkdownRenderer, normalizeMathDelimiters } from './MarkdownRenderer';

afterEach(cleanup);

const LAZY_CHUNK_TIMEOUT = 15000;

describe('MarkdownRenderer math', () => {
  it('renders inline and display LaTeX instead of raw dollar signs', async () => {
    const { container } = render(
      <MarkdownRenderer
        text={[
          'The expansion of $(a + b)^n$ uses $\\binom{n}{k}$.',
          '',
          '$$',
          '\\binom{n}{k} = \\frac{n!}{k!(n-k)!}',
          '$$',
        ].join('\n')}
      />,
    );

    await waitFor(
      () => {
        expect(container.querySelectorAll('.katex').length).toBeGreaterThanOrEqual(3);
      },
      { timeout: LAZY_CHUNK_TIMEOUT },
    );
    expect(container.querySelector('.katex-display')).toBeTruthy();
    expect(container.querySelector('.katex-mathml')).toBeTruthy();
    expect(container.textContent).not.toContain('$');
  });

  it('renders single-line double-dollar math as display math', async () => {
    const { container } = render(
      <MarkdownRenderer text={'For any row $n$: $$ \\binom{n}{k} = \\frac{n!}{k!(n-k)!} $$'} />,
    );

    await waitFor(
      () => {
        expect(container.querySelectorAll('.katex').length).toBeGreaterThanOrEqual(2);
      },
      { timeout: LAZY_CHUNK_TIMEOUT },
    );
    expect(container.querySelector('.katex-display')).toBeTruthy();
    expect(container.textContent).not.toContain('$');
  });

  it('defers KaTeX rendering until the reply settles', async () => {
    const text = 'Row $n$ has $n+1$ entries.';
    const { container, rerender } = render(<MarkdownRenderer text={text} streaming />);

    await waitFor(
      () => {
        expect(container.querySelector('p')).toBeTruthy();
      },
      { timeout: LAZY_CHUNK_TIMEOUT },
    );
    expect(container.querySelectorAll('.katex').length).toBe(0);

    rerender(<MarkdownRenderer text={text} streaming={false} />);
    await waitFor(
      () => {
        expect(container.querySelectorAll('.katex').length).toBe(2);
      },
      { timeout: LAZY_CHUNK_TIMEOUT },
    );
  });

  it('shows message text immediately while the markdown chunk loads', () => {
    const { container } = render(<MarkdownRenderer text="Plain fallback text" />);
    expect(container.textContent).toContain('Plain fallback text');
  });
});

describe('normalizeMathDelimiters', () => {
  it('turns single-line display math into a block', () => {
    expect(normalizeMathDelimiters('before $$ x^2 $$ after')).toBe(
      'before \n\n$$\nx^2\n$$\n\n after',
    );
  });

  it('leaves fenced code and inline code untouched', () => {
    const fenced = ['```tex', '$$ x^2 $$', '```'].join('\n');
    expect(normalizeMathDelimiters(fenced)).toBe(fenced);
    expect(normalizeMathDelimiters('use `$$ x $$` literally')).toBe('use `$$ x $$` literally');
  });
});
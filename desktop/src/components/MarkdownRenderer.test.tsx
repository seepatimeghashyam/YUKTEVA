import { cleanup, render } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { MarkdownRenderer, normalizeMathDelimiters } from './MarkdownRenderer';

afterEach(cleanup);

describe('MarkdownRenderer math', () => {
  it('renders inline and display LaTeX instead of raw dollar signs', () => {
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

    const katex = container.querySelectorAll('.katex');
    expect(katex.length).toBeGreaterThanOrEqual(3);
    expect(container.querySelector('.katex-display')).toBeTruthy();
    expect(container.querySelector('.katex-mathml')).toBeTruthy();
    expect(container.textContent).not.toContain('$');
  });

  it('renders single-line double-dollar math as display math', () => {
    const { container } = render(
      <MarkdownRenderer text={'For any row $n$: $$ \\binom{n}{k} = \\frac{n!}{k!(n-k)!} $$'} />,
    );

    expect(container.querySelectorAll('.katex').length).toBeGreaterThanOrEqual(2);
    expect(container.querySelector('.katex-display')).toBeTruthy();
    expect(container.textContent).not.toContain('$');
  });

  it('defers KaTeX rendering until the reply settles', () => {
    const text = 'Row $n$ has $n+1$ entries.';
    const { container, rerender } = render(<MarkdownRenderer text={text} streaming />);
    expect(container.querySelectorAll('.katex').length).toBe(0);

    rerender(<MarkdownRenderer text={text} streaming={false} />);
    expect(container.querySelectorAll('.katex').length).toBe(2);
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

import { memo, useEffect, useRef, useState, type ReactNode } from 'react';
import ReactMarkdown, { type Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import remarkMath from 'remark-math';
import rehypeHighlight from 'rehype-highlight';
import rehypeKatex from 'rehype-katex';
import 'katex/dist/katex.min.css';
import { Check, Copy } from 'lucide-react';
import { copyTextToClipboard } from '../lib/clipboard';

interface HastNode {
  type?: string;
  tagName?: string;
  value?: string;
  properties?: Record<string, unknown>;
  children?: HastNode[];
}

function hastText(node?: HastNode): string {
  if (!node) return '';
  if (node.type === 'text') return node.value ?? '';
  return (node.children ?? []).map(hastText).join('');
}

const LANGUAGE_LABELS: Record<string, string> = {
  ts: 'TypeScript',
  typescript: 'TypeScript',
  tsx: 'TSX',
  js: 'JavaScript',
  javascript: 'JavaScript',
  jsx: 'JSX',
  py: 'Python',
  python: 'Python',
  rs: 'Rust',
  rust: 'Rust',
  sh: 'Shell',
  bash: 'Shell',
  zsh: 'Shell',
  powershell: 'PowerShell',
  ps1: 'PowerShell',
  json: 'JSON',
  css: 'CSS',
  html: 'HTML',
  sql: 'SQL',
  toml: 'TOML',
  yaml: 'YAML',
  yml: 'YAML',
  md: 'Markdown',
  markdown: 'Markdown',
  text: 'Text',
  txt: 'Text',
};

function CodeBlock({
  language,
  raw,
  children,
}: {
  language: string;
  raw: string;
  children: ReactNode;
}) {
  const [state, setState] = useState<'idle' | 'copied' | 'failed'>('idle');
  const timer = useRef<number | null>(null);

  useEffect(
    () => () => {
      if (timer.current !== null) window.clearTimeout(timer.current);
    },
    [],
  );

  const handleCopy = async () => {
    try {
      await copyTextToClipboard(raw);
      setState('copied');
    } catch {
      setState('failed');
    }
    if (timer.current !== null) window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setState('idle'), 1600);
  };

  const label = LANGUAGE_LABELS[language.toLowerCase()] ?? language.toUpperCase();

  return (
    <div className="code-shell">
      <div className="code-head">
        <span className="code-lang">{label}</span>
        <button
          type="button"
          className="code-copy"
          data-state={state}
          onClick={() => void handleCopy()}
          aria-label={state === 'copied' ? 'Code copied' : 'Copy code'}
        >
          {state === 'copied' ? (
            <Check className="h-3.5 w-3.5" />
          ) : (
            <Copy className="h-3.5 w-3.5" />
          )}
          <span>{state === 'copied' ? 'Copied' : state === 'failed' ? 'Copy failed' : 'Copy'}</span>
        </button>
      </div>
      <pre className="code-pre">{children}</pre>
    </div>
  );
}

const components: Components = {
  pre({ node, children }) {
    const preNode = node as unknown as HastNode | undefined;
    const codeNode =
      preNode?.children?.find((child) => child.tagName === 'code') ?? preNode?.children?.[0];
    const classNameValue = codeNode?.properties?.className;
    const classes = Array.isArray(classNameValue)
      ? classNameValue.join(' ')
      : typeof classNameValue === 'string'
        ? classNameValue
        : '';
    const language = /language-([\w+#.-]+)/.exec(classes)?.[1] ?? 'text';
    const raw = hastText(codeNode).replace(/\n$/, '');

    return (
      <CodeBlock language={language} raw={raw}>
        {children}
      </CodeBlock>
    );
  },

  code({ className, children }) {
    return <code className={className}>{children}</code>;
  },

  table({ children }) {
    return (
      <div className="my-3 overflow-x-auto rounded-xl border border-line">
        <table>{children}</table>
      </div>
    );
  },

  a({ href, children }) {
    return (
      <a href={href} target="_blank" rel="noopener noreferrer">
        {children}
      </a>
    );
  },
};

/**
 * Models often write display math on a single line (`$$ ... $$`) inside a
 * paragraph. remark-math only treats `$$` as flow math when the delimiters sit
 * on their own lines, so normalise those into block math first while leaving
 * fenced code blocks and inline code untouched.
 */
export function normalizeMathDelimiters(text: string): string {
  if (!text.includes('$$')) return text;
  const lines = text.split('\n');
  const output: string[] = [];
  let fence: string | null = null;
  for (const line of lines) {
    const fenceMatch = /^\s*(`{3,}|~{3,})/.exec(line);
    if (fenceMatch) {
      const marker = fenceMatch[1][0];
      if (fence === null) fence = marker;
      else if (fence === marker) fence = null;
      output.push(line);
      continue;
    }
    if (fence !== null || !line.includes('$$')) {
      output.push(line);
      continue;
    }
    const segments = line.split(/(`+[^`]*`+)/g);
    const transformed = segments
      .map((segment, index) => {
        if (index % 2 === 1) return segment;
        return segment.replace(
          /\$\$([^$\n]+?)\$\$/g,
          (_match, math: string) => `\n\n$$\n${math.trim()}\n$$\n\n`,
        );
      })
      .join('');
    output.push(transformed);
  }
  return output.join('\n');
}

const REMARK_PLUGINS = [remarkGfm, remarkMath];
const REHYPE_PLUGINS = [rehypeHighlight, rehypeKatex];
const REHYPE_STREAMING: [] = [];

function MarkdownRendererInner({
  text,
  streaming = false,
}: {
  text: string;
  streaming?: boolean;
}) {
  // Syntax highlighting walks every code token; defer it until the reply
  // settles so fast token deltas stay cheap to repaint.
  return (
    <ReactMarkdown
      remarkPlugins={REMARK_PLUGINS}
      rehypePlugins={streaming ? REHYPE_STREAMING : REHYPE_PLUGINS}
      components={components}
    >
      {normalizeMathDelimiters(text)}
    </ReactMarkdown>
  );
}

export const MarkdownRenderer = memo(MarkdownRendererInner);

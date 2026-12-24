import { memo, useEffect, useRef, useState, type ReactNode } from 'react';
import ReactMarkdown, {
  defaultUrlTransform,
  type Components,
  type UrlTransform,
} from 'react-markdown';
import remarkGfm from 'remark-gfm';
import remarkMath from 'remark-math';
import rehypeHighlight from 'rehype-highlight';
import rehypeKatex from 'rehype-katex';
import 'katex/dist/katex.min.css';
import { Check, Copy } from 'lucide-react';
import { copyTextToClipboard } from '../lib/clipboard';
import { normalizeMathDelimiters } from '../lib/markdownMath';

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
  img({ src, alt }) {
    const url = typeof src === 'string' ? src : '';
    // S6: a remote http(s) image is a tracking pixel at best; show a safe
    // placeholder instead of letting the webview fetch it.
    if (/^https?:\/\//i.test(url)) {
      return (
        <span
          className="md-img-blocked"
          data-md-image="blocked"
          role="img"
          aria-label={alt ? `Remote image blocked: ${alt}` : 'Remote image blocked'}
          title={url}
        >
          Remote image blocked{alt ? `: ${alt}` : ''}
        </span>
      );
    }
    return <img src={url} alt={alt ?? ''} loading="lazy" />;
  },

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
      <div className="markdown-table-wrap" role="region" aria-label="Scrollable table" tabIndex={0}>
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

const REMARK_PLUGINS = [remarkGfm, remarkMath];
const REHYPE_PLUGINS = [rehypeHighlight, rehypeKatex];
const REHYPE_STREAMING: [] = [];

// S6: attachment and local image sources (blob:, data:, the Tauri asset
// protocol) survive the URL transform; everything else keeps the default
// sanitising behaviour, and the img component above blocks remote http(s).
const LOCAL_IMAGE_SOURCE = /^(blob:|data:|asset:|file:|https?:\/\/asset\.localhost)/i;

const urlTransform: UrlTransform = (url, _key, node) => {
  if (node.tagName === 'img' && LOCAL_IMAGE_SOURCE.test(url)) {
    return url;
  }
  return defaultUrlTransform(url);
};

export const MarkdownContent = memo(function MarkdownContent({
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
      urlTransform={urlTransform}
    >
      {normalizeMathDelimiters(text)}
    </ReactMarkdown>
  );
});

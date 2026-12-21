import { lazy, memo, Suspense } from 'react';

export { normalizeMathDelimiters } from '../lib/markdownMath';

// Keep react-markdown, remark/rehype plugins and KaTeX CSS out of the startup
// bundle; the chunk loads the first time a message actually has markdown content.
const MarkdownContent = lazy(() =>
  import('./MarkdownContent').then((module) => ({ default: module.MarkdownContent })),
);

function MarkdownFallback({ text }: { text: string }) {
  return (
    <div className="whitespace-pre-wrap break-words" data-markdown-pending="true">
      {text}
    </div>
  );
}

function MarkdownRendererInner({
  text,
  streaming = false,
}: {
  text: string;
  streaming?: boolean;
}) {
  return (
    <Suspense fallback={<MarkdownFallback text={text} />}>
      <MarkdownContent text={text} streaming={streaming} />
    </Suspense>
  );
}

export const MarkdownRenderer = memo(MarkdownRendererInner);

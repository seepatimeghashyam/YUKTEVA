/**
 * Models often write display math on a single line (`$$ ... $$`) inside a
 * paragraph. remark-math only treats `$$` as flow math when the delimiters sit
 * on their own lines, so normalise those into block math first while leaving
 * fenced code blocks and inline code untouched.
 *
 * Kept free of React/markdown imports so it can be tested and imported without
 * pulling the lazy markdown bundle into the startup chunk.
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

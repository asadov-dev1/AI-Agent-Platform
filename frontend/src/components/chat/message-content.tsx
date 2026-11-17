'use client';

import { useState, type ReactElement, type ReactNode } from 'react';

/**
 * Minimal, safe Markdown subset for assistant replies: fenced code blocks,
 * inline code, **bold**, *italic*, headings, bullet/numbered lists and
 * http(s) links. Output is built from React elements only — never
 * innerHTML — so model output cannot inject markup or script. Anything not
 * recognised is rendered as plain text.
 */

export type Block =
  | { kind: 'code'; lang: string; text: string }
  | { kind: 'heading'; level: number; text: string }
  | { kind: 'list'; ordered: boolean; items: string[] }
  | { kind: 'para'; text: string };

export function parseBlocks(source: string): Block[] {
  const lines = source.replace(/\r\n?/g, '\n').split('\n');
  const blocks: Block[] = [];
  let para: string[] = [];
  const flush = () => { if (para.length) { blocks.push({ kind: 'para', text: para.join('\n') }); para = []; } };
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const fence = /^\s*```\s*([\w+#.-]*)\s*$/.exec(line);
    if (fence) {
      flush();
      const body: string[] = [];
      i++;
      while (i < lines.length && !/^\s*```\s*$/.test(lines[i])) { body.push(lines[i]); i++; }
      blocks.push({ kind: 'code', lang: fence[1], text: body.join('\n') });
      continue;
    }
    const heading = /^(#{1,4})\s+(.+)$/.exec(line);
    if (heading) { flush(); blocks.push({ kind: 'heading', level: heading[1].length, text: heading[2] }); continue; }
    const bullet = /^\s*[-*•]\s+(.+)$/.exec(line);
    const numbered = /^\s*\d+[.)]\s+(.+)$/.exec(line);
    if (bullet || numbered) {
      flush();
      const ordered = Boolean(numbered);
      const last = blocks[blocks.length - 1];
      const text = (bullet ?? numbered)![1];
      if (last && last.kind === 'list' && last.ordered === ordered) last.items.push(text);
      else blocks.push({ kind: 'list', ordered, items: [text] });
      continue;
    }
    if (line.trim() === '') { flush(); continue; }
    para.push(line);
  }
  flush();
  return blocks;
}

const INLINE = /(`[^`\n]+`|\*\*[^*\n]+\*\*|\*[^*\n]+\*|\[[^\]\n]+\]\((https?:\/\/[^)\s]+)\)|https?:\/\/[^\s<>()]+[^\s<>().,;:!?'"])/g;

export function renderInline(text: string): ReactNode[] {
  const out: ReactNode[] = [];
  let last = 0;
  let key = 0;
  for (const m of text.matchAll(INLINE)) {
    const token = m[0];
    const start = m.index ?? 0;
    if (start > last) out.push(text.slice(last, start));
    if (token.startsWith('`')) out.push(<code key={key++} className="md-code-inline">{token.slice(1, -1)}</code>);
    else if (token.startsWith('**')) out.push(<strong key={key++}>{token.slice(2, -2)}</strong>);
    else if (token.startsWith('*')) out.push(<em key={key++}>{token.slice(1, -1)}</em>);
    else if (token.startsWith('[')) {
      const label = token.slice(1, token.indexOf(']'));
      out.push(<a key={key++} href={m[2]} target="_blank" rel="noopener noreferrer nofollow">{label}</a>);
    } else out.push(<a key={key++} href={token} target="_blank" rel="noopener noreferrer nofollow">{token}</a>);
    last = start + token.length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

export function CopyButton({ text, label = 'Copy' }: { text: string; label?: string }): ReactElement {
  const [state, setState] = useState<'idle' | 'copied' | 'failed'>('idle');
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setState('copied');
    } catch {
      setState('failed');
    }
    window.setTimeout(() => setState('idle'), 1500);
  };
  return (
    <button type="button" className="message-action" onClick={() => void copy()} aria-label={label}>
      {state === 'copied' ? 'Copied' : state === 'failed' ? 'Copy failed' : label}
      <span className="visually-hidden" role="status" aria-live="polite">{state === 'copied' ? 'Copied to clipboard' : ''}</span>
    </button>
  );
}

export function MessageContent({ text }: { text: string }): ReactElement {
  const blocks = parseBlocks(text);
  return (
    <div className="message-text md">
      {blocks.map((b, i) => {
        if (b.kind === 'code') {
          return (
            <div key={i} className="md-code">
              <div className="md-code-head">
                <span>{b.lang || 'code'}</span>
                <CopyButton text={b.text} label="Copy code" />
              </div>
              <pre><code>{b.text}</code></pre>
            </div>
          );
        }
        if (b.kind === 'heading') {
          const Tag = (`h${Math.min(6, b.level + 2)}`) as 'h3' | 'h4' | 'h5' | 'h6';
          return <Tag key={i} className="md-heading">{renderInline(b.text)}</Tag>;
        }
        if (b.kind === 'list') {
          const items = b.items.map((it, j) => <li key={j}>{renderInline(it)}</li>);
          return b.ordered ? <ol key={i}>{items}</ol> : <ul key={i}>{items}</ul>;
        }
        return <p key={i}>{renderInline(b.text)}</p>;
      })}
    </div>
  );
}

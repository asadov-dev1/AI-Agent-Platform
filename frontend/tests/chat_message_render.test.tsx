import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { MessageContent, parseBlocks } from '@/components/chat/message-content';
import { MessageItemComponent } from '@/components/chat/message-item';
import type { MessageItem } from '@/types/api';

afterEach(() => cleanup());

const msg = (over: Partial<MessageItem>): MessageItem => ({
  id: 1, conversation_id: 1, role: 'assistant', content: 'hi', status: 'completed',
  selected_agent_id: 'coder', selected_model: 'm1', created_at: '2026-11-17T10:00:00Z', ...over,
});
const names = { getModelDisplayName: (id: string) => `Model ${id}`, getAgentDisplayName: (id: string) => `Agent ${id}` };

describe('parseBlocks', () => {
  it('splits code fences, headings, lists and paragraphs', () => {
    const b = parseBlocks('# Title\n\nIntro line\n\n- a\n- b\n\n1. one\n2. two\n\n```py\nprint(1)\n```');
    expect(b.map((x) => x.kind)).toEqual(['heading', 'para', 'list', 'list', 'code']);
    expect(b[4]).toEqual({ kind: 'code', lang: 'py', text: 'print(1)' });
  });
  it('keeps an unterminated fence as code until the end', () => {
    expect(parseBlocks('```\nx\ny')).toEqual([{ kind: 'code', lang: '', text: 'x\ny' }]);
  });
});

describe('MessageContent', () => {
  it('never renders model-provided HTML as markup', () => {
    const { container } = render(<MessageContent text={'<img src=x onerror=alert(1)> <script>alert(2)</script> **bold**'} />);
    expect(container.querySelector('img')).toBeNull();
    expect(container.querySelector('script')).toBeNull();
    expect(container.textContent).toContain('<img src=x onerror=alert(1)>');
    expect(container.querySelector('strong')?.textContent).toBe('bold');
  });
  it('only links http(s) URLs and opens them safely', () => {
    const { container } = render(<MessageContent text={'[ok](https://example.com) [bad](javascript:alert(1)) see https://a.test/x.'} />);
    const links = Array.from(container.querySelectorAll('a'));
    expect(links.map((a) => a.getAttribute('href'))).toEqual(['https://example.com', 'https://a.test/x']);
    for (const a of links) expect(a.getAttribute('rel')).toContain('noopener');
  });
});

describe('MessageItemComponent', () => {
  it('shows author, agent/model and copy action; copies the reply', async () => {
    const writeText = vi.fn(async () => undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    render(<MessageItemComponent message={msg({ content: 'answer' })} {...names} />);
    expect(screen.getByText('Agent coder')).toBeTruthy();
    expect(screen.getByText('Model m1')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Copy reply' }));
    await screen.findByText('Copied');
    expect(writeText).toHaveBeenCalledWith('answer');
  });
  it('failed reply shows error and Retry; pending shows status without actions', () => {
    const onRetry = vi.fn();
    const { rerender } = render(<MessageItemComponent message={msg({ status: 'failed', content: '', error: 'boom' })} {...names} onRetry={onRetry} />);
    expect(screen.getByRole('alert').textContent).toBe('boom');
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(onRetry).toHaveBeenCalledWith(1);
    rerender(<MessageItemComponent message={msg({ status: 'pending', content: '' })} {...names} />);
    expect(screen.getByRole('status').textContent).toContain('Working on it');
    expect(screen.queryByRole('button')).toBeNull();
  });
});

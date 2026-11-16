import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import React from 'react';
import { hydrateRoot } from 'react-dom/client';
import { renderToString } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/components/providers/auth-provider', () => ({
  useAuth: () => ({
    isAuthenticated: true,
    requestAuthenticated: async () => [],
    getAccessToken: () => 'tok',
    refreshSession: async () => undefined,
  }),
}));

const apiMocks = vi.hoisted(() => ({
  listReviews: vi.fn(),
  approveTask: vi.fn(async () => ({})),
  preparePullRequest: vi.fn(async () => ({})),
  publishTask: vi.fn(async () => ({})),
  reviewTask: vi.fn(async () => ({})),
}));
vi.mock('@/lib/api/code', async (importOriginal) => ({ ...(await importOriginal<typeof import('@/lib/api/code')>()), ...apiMocks }));

import { FileBrowser } from '@/components/platform/code-browser';
import { DiffViewer } from '@/components/platform/code-diff';
import { PublishPanel } from '@/components/platform/code-review';
import { approvalNeeds, parseUnifiedDiff, reviewMatches, safeHttpUrl, shortSha, sortTree } from '@/lib/code';
import type { CodeProject, CodeTask, Review, TaskDiff } from '@/types/code';

afterEach(() => { cleanup(); vi.clearAllMocks(); });

const DIFF = [
  'diff --git a/app/calc.py b/app/calc.py',
  '--- a/app/calc.py',
  '+++ b/app/calc.py',
  '@@ -1,3 +1,4 @@',
  ' def add(a, b):',
  '-    return a+b',
  '+    return a + b',
  '+# <img src=x onerror="window.__xss=1">',
  ' ',
  'diff --git a/Dockerfile b/Dockerfile',
  'new file mode 100644',
  '--- /dev/null',
  '+++ b/Dockerfile',
  '@@ -0,0 +1 @@',
  '+FROM python:3.12',
].join('\n');

const taskDiff = (over: Partial<TaskDiff> = {}): TaskDiff => ({
  base_commit: 'a'.repeat(40), head_commit: 'b'.repeat(40), dirty: false, diff: DIFF, truncated: false,
  files: [{ status: 'M', path: 'app/calc.py', sensitive: false }, { status: 'A', path: 'Dockerfile', sensitive: true }],
  additions: 3, deletions: 1, diff_sha256: 'sha-1', ...over,
});

const task = (over: Partial<CodeTask> = {}): CodeTask => ({
  id: 5, code_project_id: 1, run_id: null, title: 'Add multiply', description: 'd', branch: 'ai/add-multiply-abc',
  base_commit: 'a'.repeat(40), head_commit: 'b'.repeat(40), status: 'ready', run_status: null, error: null, summary: null,
  review_verdict: 'attention', approved_commit: null, approved_at: null, approved_acknowledged: [], pull_request: null,
  dirty: false, created_at: '2026-11-16T00:00:00Z', updated_at: '2026-11-16T00:00:00Z', ...over,
});

const project = { id: 1, host: 'github.com', repo_path: 'acme/demo', default_branch: 'main', can_push: true } as CodeProject;

const review = (over: Partial<Review> = {}): Review => ({
  id: 1, task_id: 5, verdict: 'attention', summary: 'ok', findings: [], tests: null, reviewer_model: 'm', reviewer_note: null,
  head_commit: 'b'.repeat(40), diff_sha256: 'sha-1', created_at: '2026-11-16T00:00:00Z', ...over,
});

describe('code helpers', () => {
  it('parses a unified diff with line numbers, statuses and counts', () => {
    const files = parseUnifiedDiff(DIFF);
    expect(files.map((f) => [f.path, f.status, f.additions, f.deletions])).toEqual([['app/calc.py', 'M', 2, 1], ['Dockerfile', 'A', 1, 0]]);
    const lines = files[0].lines;
    expect(lines[0].kind).toBe('hunk');
    expect(lines[1]).toMatchObject({ kind: 'ctx', oldNo: 1, newNo: 1 });
    expect(lines[2]).toMatchObject({ kind: 'del', oldNo: 2, newNo: null });
    expect(lines[3]).toMatchObject({ kind: 'add', oldNo: null, newNo: 2 });
    expect(parseUnifiedDiff('')).toEqual([]);
  });

  it('only treats http(s) URLs as links, and shortens commits', () => {
    expect(safeHttpUrl('https://github.com/a/b/pull/1')).toBe('https://github.com/a/b/pull/1');
    expect(safeHttpUrl('javascript:alert(1)')).toBeNull();
    expect(safeHttpUrl('data:text/html,x')).toBeNull();
    expect(safeHttpUrl(undefined)).toBeNull();
    expect(shortSha('0123456789abcdef')).toBe('01234567');
    expect(shortSha(null)).toBe('—');
  });

  it('binds a review to the diff it examined and derives approval requirements', () => {
    expect(reviewMatches(review(), 'sha-1')).toBe(true);
    expect(reviewMatches(review(), 'sha-2')).toBe(false);
    expect(reviewMatches(undefined, 'sha-1')).toBe(false);
    const needs = approvalNeeds(review({ findings: [
      { severity: 'info', category: 'sensitive', rule: 'path.sensitive', message: 'm', path: 'Dockerfile', line: null, source: 'static' },
      { severity: 'high', category: 'security', rule: 'code.os_system', message: 'm', path: null, line: null, source: 'static' },
    ] }));
    expect(needs).toEqual({ sensitive: true, blocking: true });
    expect(approvalNeeds(undefined)).toEqual({ sensitive: false, blocking: false });
  });

  it('lists directories before files', () => {
    const sorted = sortTree([{ name: 'b.py', path: 'b.py', type: 'file', size: 1 }, { name: 'z', path: 'z', type: 'dir', size: null }, { name: 'a', path: 'a', type: 'dir', size: null }]);
    expect(sorted.map((e) => e.name)).toEqual(['a', 'z', 'b.py']);
  });
});

describe('DiffViewer', () => {
  it('renders every file, flags sensitive paths and shows content as text, never HTML', () => {
    const { container } = render(<DiffViewer diff={taskDiff()} />);
    expect(screen.getByRole('region', { name: 'Changes in app/calc.py' })).toBeTruthy();
    expect(screen.getByText('sensitive path')).toBeTruthy();
    expect(container.querySelector('img')).toBeNull();
    expect(screen.getByText(/<img src=x onerror/)).toBeTruthy();
    expect((window as unknown as { __xss?: number }).__xss).toBeUndefined();
    fireEvent.click(screen.getByRole('button', { name: /app\/calc.py/ }));
    expect(screen.queryByText('return a + b')).toBeNull();
  });

  it('shows an empty state when nothing changed', () => {
    render(<DiffViewer diff={taskDiff({ diff: '', files: [], additions: 0, deletions: 0 })} />);
    expect(screen.getByText('No changes against the base commit.')).toBeTruthy();
  });

  it('hydrates server-rendered markup without mismatches', async () => {
    const element = <DiffViewer diff={taskDiff()} />;
    const html = renderToString(element);
    const host = document.createElement('div');
    host.innerHTML = html;
    document.body.appendChild(host);
    const errors = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    await act(async () => { hydrateRoot(host, element); });
    expect(errors).not.toHaveBeenCalled();
    errors.mockRestore();
    host.remove();
  });
});

describe('FileBrowser', () => {
  const dirs: Record<string, { name: string; path: string; type: 'dir' | 'file'; size: number | null }[]> = {
    '': [{ name: 'app', path: 'app', type: 'dir', size: null }, { name: 'README.md', path: 'README.md', type: 'file', size: 8 }],
    app: [{ name: 'calc.py', path: 'app/calc.py', type: 'file', size: 30 }],
  };
  const loadDir = async (path: string) => dirs[path] ?? [];
  const loadFile = async (path: string) => {
    if (path === '.env') throw new Error('This file looks like it holds credentials and is not readable here');
    return { path, content: `content of ${path}`, size: 12, language: 'python' };
  };

  it('browses lazily, opens files read-only and surfaces refusals', async () => {
    render(<FileBrowser loadDir={loadDir} loadFile={loadFile} readOnlyReason="The main checkout is read-only." />);
    await screen.findByRole('treeitem', { name: /app\// });
    expect(screen.queryByRole('treeitem', { name: 'calc.py' })).toBeNull();
    fireEvent.click(screen.getByRole('treeitem', { name: /app\// }));
    fireEvent.click(await screen.findByRole('treeitem', { name: 'calc.py' }));
    const area = (await screen.findByLabelText('Contents of app/calc.py')) as HTMLTextAreaElement;
    expect(area.value).toBe('content of app/calc.py');
    expect(area.readOnly).toBe(true);
    expect(screen.queryByRole('button', { name: 'Save' })).toBeNull();
    expect(screen.getByText('The main checkout is read-only.')).toBeTruthy();
  });

  it('edits and saves only when a save handler is provided', async () => {
    const saveFile = vi.fn(async () => undefined);
    render(<FileBrowser loadDir={loadDir} loadFile={loadFile} saveFile={saveFile} />);
    fireEvent.click(await screen.findByRole('treeitem', { name: 'README.md' }));
    const area = (await screen.findByLabelText('Edit README.md')) as HTMLTextAreaElement;
    const save = screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    fireEvent.change(area, { target: { value: 'new text' } });
    expect(screen.getByText('unsaved changes')).toBeTruthy();
    fireEvent.click(save);
    await waitFor(() => expect(saveFile).toHaveBeenCalledWith('README.md', 'new text'));
  });

  it('shows the server error when a file cannot be opened', async () => {
    render(<FileBrowser loadDir={loadDir} loadFile={loadFile} openPath=".env" />);
    expect((await screen.findByRole('alert')).textContent).toMatch(/credentials/);
  });
});

describe('PublishPanel approval gating', () => {
  it('cannot approve while there are uncommitted changes or without acknowledging sensitive files', async () => {
    apiMocks.listReviews.mockResolvedValue([review({ findings: [{ severity: 'info', category: 'sensitive', rule: 'path.sensitive', message: 'CI', path: 'Dockerfile', line: null, source: 'static' }] })]);
    const { rerender } = render(<PublishPanel task={task({ dirty: true })} project={project} diff={taskDiff({ dirty: true })} onChanged={() => undefined} />);
    const approve = async () => (await screen.findByRole('button', { name: /Approve commit/ })) as HTMLButtonElement;
    expect((await approve()).disabled).toBe(true);
    expect(screen.getByText(/uncommitted changes/)).toBeTruthy();

    rerender(<PublishPanel task={task()} project={project} diff={taskDiff()} onChanged={() => undefined} />);
    await waitFor(async () => expect(await screen.findByLabelText(/sensitive files/)).toBeTruthy());
    expect((await approve()).disabled).toBe(true);
    fireEvent.click(screen.getByLabelText(/sensitive files/));
    expect((await approve()).disabled).toBe(false);
    fireEvent.click(await approve());
    await waitFor(() => expect(apiMocks.approveTask).toHaveBeenCalledWith(expect.anything(), 5, 'b'.repeat(40), true, false));
  });

  it('publishing needs an approved current commit, a prepared pull request and push rights', async () => {
    apiMocks.listReviews.mockResolvedValue([review()]);
    const pr = { title: 'T', body: 'B', base: 'main', head: 'ai/add-multiply-abc' };
    const publish = async () => (await screen.findByRole('button', { name: /Push branch and open draft/ })) as HTMLButtonElement;
    const { rerender } = render(<PublishPanel task={task({ pull_request: pr })} project={project} diff={taskDiff()} onChanged={() => undefined} />);
    expect((await publish()).disabled).toBe(true); // not approved
    rerender(<PublishPanel task={task({ pull_request: pr, approved_commit: 'c'.repeat(40) })} project={project} diff={taskDiff()} onChanged={() => undefined} />);
    expect((await publish()).disabled).toBe(true); // approval is for a different commit
    rerender(<PublishPanel task={task({ pull_request: pr, approved_commit: 'b'.repeat(40) })} project={{ ...project, can_push: false }} diff={taskDiff()} onChanged={() => undefined} />);
    expect((await publish()).disabled).toBe(true); // read-only connection
    expect(screen.getByText(/cannot be published from here/)).toBeTruthy();
    rerender(<PublishPanel task={task({ pull_request: pr, approved_commit: 'b'.repeat(40) })} project={project} diff={taskDiff()} onChanged={() => undefined} />);
    expect((await publish()).disabled).toBe(false);
  });

  it('renders only safe pull request links after publishing', async () => {
    apiMocks.listReviews.mockResolvedValue([]);
    render(<PublishPanel task={task({ status: 'published', pull_request: { url: 'javascript:alert(1)' } })} project={project} diff={taskDiff()} onChanged={() => undefined} />);
    expect(await screen.findByText(/Published as a draft pull request/)).toBeTruthy();
    expect(screen.queryByRole('link')).toBeNull();
  });
});

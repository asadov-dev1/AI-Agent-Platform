import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/components/providers/auth-provider', () => ({
  useAuth: () => ({
    isAuthenticated: true,
    requestAuthenticated: async (path: string) => {
      if (path.startsWith('/api/v1/research/sources/')) {
        return {
          id: 7, research_id: 1, url: 'https://a.example/p', title: 'Alpha', domain: 'a.example', published_at: '2026-09-01T00:00:00Z',
          snippet: 's', fetched: true, carried_from_id: null, retrieved_at: '2026-11-16T00:00:00Z',
          provenance: [{ tool: 'web_search', step_id: 'q1', query: 'fusion' }],
          content: 'Intro. Fusion plant output rose by twelve percent during 2025 at the Alpha facility. More.',
        };
      }
      return [];
    },
    getAccessToken: () => 'tok',
    refreshSession: async () => undefined,
  }),
}));

import { EvidenceViewer } from '@/components/platform/research-evidence';
import { ExportControls, ReportView } from '@/components/platform/research-report';
import * as researchApi from '@/lib/api/research';
import { citationTargets, describeStatus, groupClaims, safeHref, splitCitations } from '@/lib/research';
import type { ReportBlock, ReportClaim, ResearchReport } from '@/types/platform';

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

const blocks: ReportBlock[] = [
  { kind: 'title', text: 'Fusion report' },
  { kind: 'h1', text: 'Key findings' },
  { kind: 'li', text: '[Fact · verified by independent sources] Output rose 12% [1][2]' },
  { kind: 'h1', text: 'Sources' },
  { kind: 'li', text: '[1] Alpha — https://a.example/p (a.example, published 2026-09-01, retrieved 2026-11-16)' },
  { kind: 'li', text: '[2] Bad — javascript:alert(1) (x, publication date unknown, retrieved 2026-11-16)' },
];

const claim = (id: number, status: ReportClaim['status'], text: string, extra: Partial<ReportClaim> = {}): ReportClaim => ({
  id, text, status, kind: 'fact', time_sensitive: false, section: 'S', supporting: [], contradicting: [],
  independent_domains: 0, note: '', challenge: null, ...extra,
});

const report: ResearchReport = {
  title: 't', question: 'q', generated_at: '2026-11-16T00:00:00Z', key_findings: [1], open_questions: [],
  critic: { outcome: 'challenged', concerns: 1 },
  stats: { sources_total: 1, sources_cited: 1, claims_total: 3, claims_by_status: {} },
  sources: [{ id: 7, title: 'Alpha', url: 'https://a.example/p', domain: 'a.example', published_at: null, retrieved_at: '2026-11-16T00:00:00Z', fetched: true }],
  claims: [
    claim(1, 'verified', 'Output rose 12%', { independent_domains: 2, supporting: [{ source_id: 7, quote: 'output rose by twelve percent during 2025' }], challenge: 'one outlet echoed' }),
    claim(2, 'unsupported', 'Output rose 90%', { note: 'No retrievable evidence supports this claim' }),
    claim(3, 'contradicted', 'Output was flat', { contradicting: [{ source_id: 7, quote: 'output rose by twelve percent during 2025' }] }),
  ],
};

describe('research helpers', () => {
  it('splits inline citations and maps them to the source list', () => {
    expect(splitCitations('A fact [1][23] end')).toEqual([
      { kind: 'text', text: 'A fact ' }, { kind: 'cite', number: 1 }, { kind: 'cite', number: 23 }, { kind: 'text', text: ' end' },
    ]);
    expect(splitCitations('no citations')).toEqual([{ kind: 'text', text: 'no citations' }]);
    expect(citationTargets(blocks).get(1)).toBe('https://a.example/p');
  });
  it('only ever links http(s) URLs', () => {
    expect(safeHref('https://a.example/x')).toBe('https://a.example/x');
    expect(safeHref('javascript:alert(1)')).toBeNull();
    expect(safeHref('data:text/html,<b>')).toBeNull();
    expect(safeHref(undefined)).toBeNull();
    expect(safeHref('not a url')).toBeNull();
  });
  it('groups claims and describes status in plain language', () => {
    const groups = groupClaims(report.claims);
    expect(groups.verified).toHaveLength(1);
    expect(groups.unsupported).toHaveLength(1);
    expect(describeStatus({ status: 'planned', report_status: 'pending' })).toBe('awaiting plan approval');
    expect(describeStatus({ status: 'completed', report_status: 'ready' })).toBe('report ready');
  });
});

describe('ReportView', () => {
  it('renders labelled findings with citation links and an unsafe source without a link', () => {
    render(<ReportView researchId={5} blocks={blocks} />);
    expect(screen.getByText('Fusion report')).toBeTruthy();
    const cites = screen.getAllByRole('link', { name: /Source [12]/ });
    expect(cites.map((c) => c.getAttribute('href'))).toEqual(['#research-5-source-1', '#research-5-source-2']); // from the finding only
    const links = Array.from(document.querySelectorAll('a')).map((a) => a.getAttribute('href'));
    expect(links).toContain('https://a.example/p');
    expect(links.some((h) => h?.startsWith('javascript:'))).toBe(false);
    expect(document.getElementById('research-5-source-1')).not.toBeNull();
  });
});

describe('EvidenceViewer', () => {
  it('shows every claim with its status, filters by status and opens the verified quote in its source', async () => {
    render(<EvidenceViewer report={report} />);
    expect(screen.getAllByRole('listitem').length).toBeGreaterThanOrEqual(3);
    expect(screen.getByText('Output rose 90%')).toBeTruthy(); // unsupported claims are not hidden
    expect(screen.getByText(/Critic: one outlet echoed/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /unsupported \(1\)/ }));
    expect(screen.queryByText('Output rose 12%')).toBeNull();
    expect(screen.getByText('Output rose 90%')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /All/ }));
    fireEvent.click(screen.getAllByRole('button', { name: 'a.example' })[0]);
    await waitFor(() => expect(screen.getByRole('region', { name: 'Source viewer' })).toBeTruthy());
    await waitFor(() => expect(document.querySelector('mark')?.textContent).toMatch(/output rose by twelve percent/i));
  });
});

describe('ExportControls', () => {
  const download = vi.fn();
  beforeEach(() => {
    vi.restoreAllMocks();
    download.mockReset();
    URL.createObjectURL = vi.fn(() => 'blob:x');
    URL.revokeObjectURL = vi.fn();
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(download);
  });
  it('downloads the chosen format with the session token', async () => {
    const fetchExport = vi.spyOn(researchApi, 'fetchExport').mockResolvedValue(new Blob(['x']));
    render(<ExportControls researchId={5} title="Fusion 2025" />);
    fireEvent.click(screen.getByRole('button', { name: 'PDF' }));
    await waitFor(() => expect(download).toHaveBeenCalled());
    expect(fetchExport).toHaveBeenCalledWith(5, 'pdf', expect.objectContaining({ getAccessToken: expect.any(Function) }));
  });
  it('reports a failed export', async () => {
    vi.spyOn(researchApi, 'fetchExport').mockRejectedValue(new Error('This research has no finished report to export'));
    render(<ExportControls researchId={5} title="x" />);
    fireEvent.click(screen.getByRole('button', { name: 'Markdown' }));
    await waitFor(() => expect(screen.getByRole('alert').textContent).toMatch(/no finished report/));
  });
});

describe('fetchExport', () => {
  it('refreshes an expired session once and surfaces server messages', async () => {
    const refresh = vi.fn(async () => undefined);
    let token = 'old';
    const responses = [new Response('{}', { status: 401 }), new Response('data', { status: 200 })];
    vi.stubGlobal('fetch', vi.fn(async (_url: string, init: RequestInit) => {
      expect((init.headers as Record<string, string>).Authorization).toBe(`Bearer ${token}`);
      token = 'new';
      return responses.shift() as Response;
    }));
    const blob = await researchApi.fetchExport(3, 'md', { getAccessToken: () => token, refreshSession: refresh });
    expect(refresh).toHaveBeenCalledTimes(1);
    expect(await blob.text()).toBe('data');
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ message: 'nope' }), { status: 409 })));
    await expect(researchApi.fetchExport(3, 'md', { getAccessToken: () => 't', refreshSession: refresh })).rejects.toThrow('nope');
    vi.unstubAllGlobals();
  });
  it('builds safe filenames', () => {
    expect(researchApi.exportFilename('../../etc/passwd: a "b"', 'pdf')).toBe('etc-passwd-a-b.pdf');
    expect(researchApi.exportFilename('', 'md')).toBe('research-report.md');
  });
});

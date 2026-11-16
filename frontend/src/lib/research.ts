import type { ClaimStatus, ReportBlock, ReportClaim, ReportSource, ResearchSummary } from '@/types/platform';

export const STATUS_LABEL: Record<ClaimStatus, string> = {
  verified: 'verified by independent sources',
  single_source: 'single source',
  outdated: 'possibly outdated',
  contradicted: 'contradicted',
  unsupported: 'unsupported',
};

export type Segment = { kind: 'text'; text: string } | { kind: 'cite'; number: number };

/** Splits "text [1][2]" into text and citation segments. */
export function splitCitations(text: string): Segment[] {
  const out: Segment[] = [];
  let last = 0;
  for (const match of text.matchAll(/\[(\d{1,3})\]/g)) {
    const index = match.index ?? 0;
    if (index > last) out.push({ kind: 'text', text: text.slice(last, index) });
    out.push({ kind: 'cite', number: Number(match[1]) });
    last = index + match[0].length;
  }
  if (last < text.length) out.push({ kind: 'text', text: text.slice(last) });
  return out;
}

/** Number -> URL, from the report's "Sources" list items ("[n] Title — URL (…)"). */
export function citationTargets(blocks: readonly ReportBlock[]): Map<number, string> {
  const targets = new Map<number, string>();
  let inSources = false;
  for (const block of blocks) {
    if (block.kind === 'h1') inSources = block.text === 'Sources';
    else if (inSources && block.kind === 'li') {
      const match = /^\[(\d{1,3})\] .*? — (\S+) \(/.exec(block.text);
      if (match) targets.set(Number(match[1]), match[2]);
    }
  }
  return targets;
}

/** Only http(s) links are ever rendered as anchors. */
export function safeHref(url: string | undefined): string | null {
  if (!url) return null;
  try {
    const parsed = new URL(url);
    return parsed.protocol === 'https:' || parsed.protocol === 'http:' ? parsed.toString() : null;
  } catch {
    return null;
  }
}

export function groupClaims(claims: readonly ReportClaim[]): Record<ClaimStatus, ReportClaim[]> {
  const groups: Record<ClaimStatus, ReportClaim[]> = { verified: [], single_source: [], outdated: [], contradicted: [], unsupported: [] };
  claims.forEach((claim) => groups[claim.status].push(claim));
  return groups;
}

export function sourceIndex(sources: readonly ReportSource[]): Map<number, ReportSource> {
  return new Map(sources.map((s) => [s.id, s]));
}

export const isResearchLive = (item: Pick<ResearchSummary, 'status'>): boolean =>
  item.status === 'queued' || item.status === 'running' || item.status === 'planned' || item.status === 'paused';

/** Plain-language state of a research for badges and lists. */
export function describeStatus(item: Pick<ResearchSummary, 'status' | 'report_status'>): string {
  if (item.status === 'planned') return 'awaiting plan approval';
  if (item.status === 'completed' && item.report_status === 'ready') return 'report ready';
  if (item.status === 'running' || item.status === 'queued') return 'researching';
  return item.status;
}

export function triggerDownload(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

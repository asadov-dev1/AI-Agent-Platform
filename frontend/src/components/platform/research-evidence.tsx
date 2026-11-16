'use client';

import { useState, type ReactElement } from 'react';

import { getSource } from '@/lib/api/research';
import { STATUS_LABEL, groupClaims, safeHref, sourceIndex } from '@/lib/research';
import { useLoader } from '@/lib/use-loader';
import type { ClaimStatus, ReportCitation, ReportClaim, ResearchReport } from '@/types/platform';
import { Badge, ErrorNote, Loading, formatDate } from '@/components/ui/panel';

const ORDER: ClaimStatus[] = ['verified', 'single_source', 'outdated', 'contradicted', 'unsupported'];

/** A stored source with the quote that was verified against it highlighted. */
export function SourceViewer({ sourceId, quote, onClose }: { sourceId: number; quote?: string; onClose: () => void }): ReactElement {
  const source = useLoader((r) => getSource(r, sourceId), [sourceId]);
  const data = source.data;
  const text = data ? (data.content ?? data.snippet) : '';
  const at = quote ? text.toLowerCase().indexOf(quote.toLowerCase().slice(0, 40)) : -1;
  const href = safeHref(data?.url);
  return (
    <div className="panel-card" role="region" aria-label="Source viewer">
      <div className="panel-card-head">
        <h3 className="panel-card-title">{data?.title || data?.domain || 'Source'}</h3>
        <button type="button" className="button-secondary panel-button-sm" onClick={onClose}>Close</button>
      </div>
      <ErrorNote message={source.error} />
      {source.loading && !data ? <Loading /> : null}
      {data ? (
        <div className="panel-stack">
          <div className="panel-muted">
            {data.domain} · {data.published_at ? `published ${formatDate(data.published_at)}` : 'publication date unknown'} · retrieved {formatDate(data.retrieved_at)}
            {data.fetched ? ' · full page read' : ' · search snippet only'}
          </div>
          {href ? <a href={href} target="_blank" rel="noopener noreferrer nofollow" className="panel-mono">{data.url}</a> : <span className="panel-mono">{data.url}</span>}
          <details>
            <summary>Discovered by ({data.provenance.length})</summary>
            <ul>
              {data.provenance.map((p, i) => (
                <li key={i} className="panel-muted">
                  {p.carried_from ? `carried over from research #${p.carried_from}` : `${p.tool ?? 'tool'} in step ${p.step_id ?? '?'}${p.query ? ` for “${p.query}”` : ''}`}
                </li>
              ))}
            </ul>
          </details>
          <pre className="panel-pre" aria-label="Stored source text">
            {at >= 0 && quote ? (
              <>
                {text.slice(0, at)}<mark>{text.slice(at, at + Math.max(quote.length, 40))}</mark>{text.slice(at + Math.max(quote.length, 40))}
              </>
            ) : text}
          </pre>
        </div>
      ) : null}
    </div>
  );
}

function Quotes({ label, items, report, onOpen }: {
  label: string;
  items: ReportCitation[];
  report: ResearchReport;
  onOpen: (sourceId: number, quote: string) => void;
}): ReactElement | null {
  if (items.length === 0) return null;
  const sources = sourceIndex(report.sources);
  return (
    <ul aria-label={label}>
      {items.map((c, i) => {
        const source = sources.get(c.source_id);
        return (
          <li key={`${c.source_id}-${i}`}>
            <span className="panel-muted">{label}: </span>“{c.quote}”{' '}
            <button type="button" className="button-quiet panel-button-sm" onClick={() => onOpen(c.source_id, c.quote)}>
              {source?.domain ?? `source ${c.source_id}`}
            </button>
          </li>
        );
      })}
    </ul>
  );
}

function ClaimRow({ claim, report, onOpen }: { claim: ReportClaim; report: ResearchReport; onOpen: (id: number, quote: string) => void }): ReactElement {
  return (
    <li className="panel-stack">
      <div className="panel-row">
        <Badge value={claim.status} />
        <Badge value={claim.kind} />
        <span>{claim.text}</span>
      </div>
      <div className="panel-muted">
        {STATUS_LABEL[claim.status]}{claim.independent_domains ? ` · ${claim.independent_domains} independent domain(s)` : ''}{claim.note ? ` · ${claim.note}` : ''}
      </div>
      {claim.challenge ? <div className="panel-muted" role="note">Critic: {claim.challenge}</div> : null}
      <Quotes label="Supports" items={claim.supporting} report={report} onOpen={onOpen} />
      <Quotes label="Contradicts" items={claim.contradicting} report={report} onOpen={onOpen} />
    </li>
  );
}

/** Every claim of the report with its verification status and the verified
 *  quotes behind it; unsupported and contradicted claims are not hidden. */
export function EvidenceViewer({ report }: { report: ResearchReport }): ReactElement {
  const [filter, setFilter] = useState<ClaimStatus | 'all'>('all');
  const [open, setOpen] = useState<{ id: number; quote: string } | null>(null);
  const groups = groupClaims(report.claims);
  return (
    <div className="panel-stack">
      <div className="panel-row" role="group" aria-label="Filter claims by status">
        <button type="button" aria-pressed={filter === 'all'} className="button-secondary panel-button-sm" onClick={() => setFilter('all')}>All ({report.claims.length})</button>
        {ORDER.map((status) => (
          <button key={status} type="button" aria-pressed={filter === status} className="button-secondary panel-button-sm" onClick={() => setFilter(status)}>
            {status.replace('_', ' ')} ({groups[status].length})
          </button>
        ))}
      </div>
      {report.critic.outcome === 'skipped' ? <div className="panel-muted" role="note">The critic could not review this evidence ({report.critic.note ?? 'unavailable'}).</div> : null}
      <ul className="panel-stack" aria-label="Claims">
        {ORDER.filter((s) => filter === 'all' || filter === s).flatMap((s) => groups[s]).map((claim) => (
          <ClaimRow key={claim.id} claim={claim} report={report} onOpen={(id, quote) => setOpen({ id, quote })} />
        ))}
      </ul>
      {open ? <SourceViewer sourceId={open.id} quote={open.quote} onClose={() => setOpen(null)} /> : null}
    </div>
  );
}

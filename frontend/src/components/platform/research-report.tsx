'use client';

import { useState, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { exportFilename, fetchExport } from '@/lib/api/research';
import { citationTargets, safeHref, splitCitations, triggerDownload } from '@/lib/research';
import type { ExportFormat, ReportBlock } from '@/types/platform';
import { ErrorNote } from '@/components/ui/panel';

const FORMATS: { format: ExportFormat; label: string }[] = [
  { format: 'md', label: 'Markdown' },
  { format: 'docx', label: 'Word (.docx)' },
  { format: 'pdf', label: 'PDF' },
];

export function ExportControls({ researchId, title }: { researchId: number; title: string }): ReactElement {
  const { getAccessToken, refreshSession } = useAuth();
  const [busy, setBusy] = useState<ExportFormat | null>(null);
  const [error, setError] = useState<string | null>(null);

  const download = async (format: ExportFormat) => {
    setBusy(format);
    setError(null);
    try {
      triggerDownload(await fetchExport(researchId, format, { getAccessToken, refreshSession }), exportFilename(title, format));
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'The export failed.');
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="panel-stack">
      <div className="panel-row" role="group" aria-label="Export report">
        <span className="panel-muted">Export:</span>
        {FORMATS.map(({ format, label }) => (
          <button key={format} type="button" className="button-secondary panel-button-sm" disabled={busy !== null} onClick={() => void download(format)}>
            {busy === format ? 'Preparing…' : label}
          </button>
        ))}
      </div>
      <ErrorNote message={error} />
    </div>
  );
}

function Cited({ text, targets, researchId }: { text: string; targets: Map<number, string>; researchId: number }): ReactElement {
  return (
    <>
      {splitCitations(text).map((segment, index) => {
        if (segment.kind === 'text') return <span key={index}>{segment.text}</span>;
        const href = safeHref(targets.get(segment.number));
        return (
          <a
            key={index}
            className="report-cite"
            href={`#research-${researchId}-source-${segment.number}`}
            title={href ?? undefined}
            aria-label={`Source ${segment.number}`}
          >[{segment.number}]</a>
        );
      })}
    </>
  );
}

/** The cited report: facts, estimates and unresolved matters are labelled in
 *  the text; [n] markers link to the numbered source list below. */
export function ReportView({ researchId, blocks }: { researchId: number; blocks: ReportBlock[] }): ReactElement {
  const targets = citationTargets(blocks);
  // "Sources" is the report's last section.
  const sourcesStart = blocks.findIndex((b) => b.kind === 'h1' && b.text === 'Sources');
  return (
    <article className="panel-stack" aria-label="Research report">
      {blocks.map((block, index) => {
        const inSources = sourcesStart >= 0 && index > sourcesStart;
        const key = `${block.kind}-${index}`;
        if (block.kind === 'title') return <h2 key={key} className="panel-card-title">{block.text}</h2>;
        if (block.kind === 'h1') return <h3 key={key} className="panel-card-title">{block.text}</h3>;
        if (block.kind === 'h2') return <h4 key={key}><strong>{block.text}</strong></h4>;
        if (block.kind === 'li') {
          const number = inSources ? /^\[(\d{1,3})\] /.exec(block.text)?.[1] : undefined;
          const href = number ? safeHref(targets.get(Number(number))) : null;
          // Source-list entries are plain text (+ a link only for a safe URL);
          // everywhere else [n] markers become links to those entries.
          return (
            <div key={key} className="report-item" id={number ? `research-${researchId}-source-${number}` : undefined}>
              {inSources ? (
                <>
                  <span>{block.text}</span>
                  {href ? <>{' '}<a href={href} target="_blank" rel="noopener noreferrer nofollow">open</a></> : null}
                </>
              ) : (
                <Cited text={block.text} targets={targets} researchId={researchId} />
              )}
            </div>
          );
        }
        return <p key={key}><Cited text={block.text} targets={targets} researchId={researchId} /></p>;
      })}
    </article>
  );
}

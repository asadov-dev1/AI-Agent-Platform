import type { ReactElement } from 'react';

import type { Certainty, MemoryItem, MemoryScope, SourceItem } from '@/types/memory';
import { Badge, formatDate } from '@/components/ui/panel';
import { safeHref } from '@/lib/research';

export const SCOPE_LABEL: Record<MemoryScope, string> = {
  user: 'Everywhere', project: 'One project', workspace: 'One workspace', agent: 'One agent',
};
export const TIER_LABEL: Record<string, string> = {
  short_term: 'Short-term', long_term: 'Long-term', episodic: 'Episodic', semantic: 'Semantic',
};
export const CERTAINTY_HELP: Record<Certainty, string> = {
  stated: 'Stated or confirmed',
  inferred: 'Inferred by an agent — not confirmed',
  uncertain: 'Unverified claim — treated as a note, never as a fact',
};

export function CertaintyBadge({ certainty }: { certainty: Certainty }): ReactElement {
  return <span title={CERTAINTY_HELP[certainty]}><Badge value={certainty === 'stated' ? 'confirmed' : certainty} /></span>;
}

export function memoryMeta(m: MemoryItem): string {
  const parts = [SCOPE_LABEL[m.scope], TIER_LABEL[m.tier] ?? m.tier];
  if (m.source === 'agent') parts.push('saved by an agent');
  if (!m.has_embedding) parts.push('text search only');
  if (m.expires_at) parts.push(`expires ${formatDate(m.expires_at)}`);
  return parts.join(' · ');
}

const SOURCE_LABEL: Record<string, string> = {
  manual: 'Added by you', agent: 'Saved by an agent', conversation: 'Conversation', message: 'Message',
  goal_run: 'Goal run', research: 'Research', code_project: 'Repository', file: 'File',
};

export const sourceLabel = (type: string): string => SOURCE_LABEL[type] ?? type;

export function SourceList({ sources }: { sources: SourceItem[] }): ReactElement {
  if (sources.length === 0) return <p className="panel-muted">No recorded source.</p>;
  return (
    <ul className="panel-stack" aria-label="Sources">
      {sources.map((s, i) => {
        // Only web sources (research citations) have a page to open; the rest are labels.
        const href = safeHref(s.source_ref ?? undefined);
        const label = s.source_ref ?? `${sourceLabel(s.source_type)}${s.source_id !== null ? ` #${s.source_id}` : ''}`;
        return (
          <li key={`${s.source_type}-${s.source_id}-${i}`} className="report-item">
            <strong>{sourceLabel(s.source_type)}</strong>{' '}
            {href ? <a href={href} target="_blank" rel="noopener noreferrer">{label}</a> : <span>{label}</span>}
            <span className="panel-muted"> · {formatDate(s.created_at)}</span>
            {s.excerpt ? <blockquote className="panel-muted">“{s.excerpt}”</blockquote> : null}
          </li>
        );
      })}
    </ul>
  );
}

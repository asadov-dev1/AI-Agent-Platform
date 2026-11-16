import { useMemo, useState, type ReactElement } from 'react';

import { Badge, Empty } from '@/components/ui/panel';
import { parseUnifiedDiff } from '@/lib/code';
import type { TaskDiff } from '@/types/code';

const STATUS_NAME: Record<string, string> = { A: 'added', M: 'modified', D: 'deleted' };

/** Side-by-line unified diff with per-file collapse. Text is rendered as text (never HTML). */
export function DiffViewer({ diff }: { diff: TaskDiff }): ReactElement {
  const files = useMemo(() => parseUnifiedDiff(diff.diff), [diff.diff]);
  const sensitive = new Set(diff.files.filter((f) => f.sensitive).map((f) => f.path));
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  if (files.length === 0) return <Empty>No changes against the base commit.</Empty>;
  const toggle = (path: string) => setCollapsed((prev) => {
    const next = new Set(prev);
    if (next.has(path)) next.delete(path); else next.add(path);
    return next;
  });
  return (
    <div className="panel-stack">
      <div className="panel-muted" role="status">
        {files.length} file(s) · <span className="diff-add-count">+{diff.additions}</span> <span className="diff-del-count">−{diff.deletions}</span>
        {diff.truncated ? ' · diff truncated for display' : ''}
      </div>
      {files.map((f) => (
        <section key={f.path} className="diff-file" aria-label={`Changes in ${f.path}`}>
          <header className="diff-file-head">
            <button type="button" className="button-quiet panel-button-sm" aria-expanded={!collapsed.has(f.path)} onClick={() => toggle(f.path)}>
              {collapsed.has(f.path) ? '▸' : '▾'} {f.path}
            </button>
            <Badge value={STATUS_NAME[f.status] ?? f.status} />
            {sensitive.has(f.path) ? <span className="badge badge-warn">sensitive path</span> : null}
            <span className="panel-muted">+{f.additions} −{f.deletions}</span>
          </header>
          {collapsed.has(f.path) ? null : (
            <table className="diff-table">
              <tbody>
                {f.lines.map((line, index) => (
                  <tr key={index} className={`diff-line diff-${line.kind}`}>
                    <td className="diff-no" aria-hidden="true">{line.oldNo ?? ''}</td>
                    <td className="diff-no" aria-hidden="true">{line.newNo ?? ''}</td>
                    <td className="diff-sign" aria-hidden="true">{line.kind === 'add' ? '+' : line.kind === 'del' ? '−' : ''}</td>
                    <td className="diff-text"><pre>{line.text}</pre></td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </section>
      ))}
    </div>
  );
}
